# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Move a finished cycle's incomplete work items on without anyone clicking "Transfer".

Upstream's manual transfer (``plane.utils.cycle_transfer_issues``) is reused for the
next-cycle path, so the progress snapshot and activity log match a manual transfer.
"""

# Python imports
import json
import logging

# Django imports
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

# Module imports
from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import Cycle, CycleIssue, Issue, State
from plane.features.models import CycleAutoTransfer, CycleTransferTarget, ProjectAutomationSettings
from plane.utils.cycle_transfer_issues import transfer_cycle_issues

logger = logging.getLogger("plane.worker")

INCOMPLETE_GROUPS = ["backlog", "unstarted", "started"]


def next_cycle_for(cycle):
    """The project's earliest cycle that has not ended yet, other than ``cycle``."""
    now = timezone.now()
    return (
        Cycle.objects.filter(project_id=cycle.project_id, archived_at__isnull=True)
        .exclude(pk=cycle.pk)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=now))
        .filter(start_date__isnull=False)
        .order_by("start_date", "created_at")
        .first()
    )


def default_state_for(project):
    """The state auto-transfer moves items into when they leave the cycle."""
    return (
        State.objects.filter(project_id=project.id, default=True, is_triage=False).first()
        or State.objects.filter(project_id=project.id, group="backlog", is_triage=False).first()
    )


def actor_for(cycle):
    """Who the activity log credits: the cycle's owner, else the project lead or creator."""
    project = cycle.project
    return cycle.owned_by_id or project.project_lead_id or project.created_by_id


def incomplete_cycle_issues(cycle):
    return CycleIssue.objects.filter(
        cycle_id=cycle.id,
        issue__archived_at__isnull=True,
        issue__is_draft=False,
        issue__state__group__in=INCOMPLETE_GROUPS,
    )


class TransferFailed(Exception):
    """The transfer could not run; the cycle stays unhandled and is retried next run."""


def move_to_default_state(cycle, actor_id):
    """Take the cycle's incomplete items out of it and into the project's default state."""
    cycle_issues = list(incomplete_cycle_issues(cycle).values_list("id", "issue_id"))
    if not cycle_issues:
        return 0
    state = default_state_for(cycle.project)
    if state is None:
        # Nowhere to put them: leave the items in the cycle rather than strand them
        raise TransferFailed("project has no default or backlog state")
    issue_ids = [issue_id for _, issue_id in cycle_issues]

    CycleIssue.objects.filter(id__in=[cycle_issue_id for cycle_issue_id, _ in cycle_issues]).delete()
    # .update() so BaseModel.save() does not overwrite updated_by with nobody
    Issue.objects.filter(id__in=issue_ids).exclude(state_id=state.id).update(
        state_id=state.id, updated_at=timezone.now()
    )

    epoch = int(timezone.now().timestamp())
    # After commit, so a rolled-back transfer logs no activity
    transaction.on_commit(
        lambda: issue_activity.delay(
            type="cycle.activity.deleted",
            requested_data=json.dumps(
                {"cycle_id": str(cycle.id), "cycle_name": cycle.name, "issues": [str(i) for i in issue_ids]}
            ),
            actor_id=str(actor_id),
            issue_id=None,
            project_id=str(cycle.project_id),
            current_instance=None,
            epoch=epoch,
            notification=True,
        )
    )
    return len(issue_ids)


def auto_transfer_cycle(cycle, target):
    """Transfer one ended cycle's incomplete items. Returns the CycleAutoTransfer row, or
    None when another worker already claimed this cycle.

    The claim and the transfer commit together: if the transfer fails, both roll back
    and the next run tries the cycle again.
    """
    actor_id = actor_for(cycle)
    to_cycle = next_cycle_for(cycle) if target == CycleTransferTarget.NEXT_CYCLE else None

    try:
        with transaction.atomic():
            # The OneToOne on cycle makes the claim: a second worker on the same cycle fails here
            record = CycleAutoTransfer.objects.create(
                cycle=cycle,
                project_id=cycle.project_id,
                workspace_id=cycle.workspace_id,
                target=CycleTransferTarget.NEXT_CYCLE if to_cycle else CycleTransferTarget.DEFAULT_STATE,
                to_cycle=to_cycle,
            )
            if to_cycle is not None:
                count = incomplete_cycle_issues(cycle).count()
                result = transfer_cycle_issues(
                    slug=cycle.workspace.slug,
                    project_id=cycle.project_id,
                    cycle_id=cycle.id,
                    new_cycle_id=to_cycle.id,
                    request=None,
                    user_id=actor_id,
                )
                if not result.get("success"):
                    raise TransferFailed(result.get("error"))
            else:
                count = move_to_default_state(cycle, actor_id)

            record.transferred_count = count
            CycleAutoTransfer.objects.filter(pk=record.pk).update(transferred_count=count)
    except IntegrityError:
        return None
    except TransferFailed as error:
        logger.warning(
            "cycle auto-transfer failed; will retry next run",
            extra={
                "cycle_id": str(cycle.id),
                "to_cycle_id": str(to_cycle.id) if to_cycle else None,
                "error": str(error),
            },
        )
        return None
    return record


def ended_cycles_due():
    """Ended, unarchived cycles in projects with auto-transfer on that it has not handled yet."""
    enabled = ProjectAutomationSettings.objects.filter(
        cycle_auto_transfer=True,
        project__archived_at__isnull=True,
        project__cycle_view=True,
    )
    rows = list(enabled.values_list("project_id", "cycle_auto_transfer_target", "cycle_auto_transfer_enabled_at"))
    targets = {project_id: target for project_id, target, _ in rows}
    if not targets:
        return [], targets
    # Only cycles that ended after the project turned auto-transfer on
    ended_since_enabled = Q()
    for project_id, _, enabled_at in rows:
        ended_since_enabled |= Q(project_id=project_id, end_date__gte=enabled_at)
    cycles = (
        Cycle.objects.filter(ended_since_enabled)
        .filter(
            archived_at__isnull=True,
            end_date__lt=timezone.now(),
            auto_transfer__isnull=True,
        )
        .select_related("project", "workspace")
        .order_by("end_date")
    )
    return list(cycles), targets


def run_cycle_auto_transfer():
    cycles, targets = ended_cycles_due()
    handled = 0
    for cycle in cycles:
        try:
            if auto_transfer_cycle(cycle, targets[cycle.project_id]) is not None:
                handled += 1
        except Exception:
            logger.exception("cycle auto-transfer failed", extra={"cycle_id": str(cycle.id)})
    return handled
