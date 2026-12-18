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


def move_to_default_state(cycle, actor_id):
    """Take the cycle's incomplete items out of it and into the project's default state."""
    cycle_issues = list(incomplete_cycle_issues(cycle).values_list("id", "issue_id"))
    if not cycle_issues:
        return 0
    issue_ids = [issue_id for _, issue_id in cycle_issues]
    state = default_state_for(cycle.project)

    CycleIssue.objects.filter(id__in=[cycle_issue_id for cycle_issue_id, _ in cycle_issues]).delete()
    if state is not None:
        # .update() so BaseModel.save() does not overwrite updated_by with nobody
        Issue.objects.filter(id__in=issue_ids).exclude(state_id=state.id).update(
            state_id=state.id, updated_at=timezone.now()
        )

    epoch = int(timezone.now().timestamp())
    issue_activity.delay(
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
    return len(issue_ids)


def auto_transfer_cycle(cycle, target):
    """Transfer one ended cycle's incomplete items. Returns the CycleAutoTransfer row, or
    None when another worker already claimed this cycle."""
    actor_id = actor_for(cycle)
    to_cycle = next_cycle_for(cycle) if target == CycleTransferTarget.NEXT_CYCLE else None

    try:
        with transaction.atomic():
            # The OneToOne on cycle makes the claim: a second run for the same cycle fails here
            record = CycleAutoTransfer.objects.create(
                cycle=cycle,
                project_id=cycle.project_id,
                workspace_id=cycle.workspace_id,
                target=CycleTransferTarget.NEXT_CYCLE if to_cycle else CycleTransferTarget.DEFAULT_STATE,
                to_cycle=to_cycle,
            )
    except IntegrityError:
        return None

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
            logger.warning(
                "cycle auto-transfer to next cycle failed",
                extra={"cycle_id": str(cycle.id), "to_cycle_id": str(to_cycle.id), "error": result.get("error")},
            )
            count = 0
    else:
        count = move_to_default_state(cycle, actor_id)

    CycleAutoTransfer.objects.filter(pk=record.pk).update(transferred_count=count)
    record.transferred_count = count
    return record


def ended_cycles_due():
    """Ended, unarchived cycles in projects with auto-transfer on that it has not handled yet."""
    enabled = ProjectAutomationSettings.objects.filter(
        cycle_auto_transfer=True,
        project__archived_at__isnull=True,
        project__cycle_view=True,
    )
    targets = dict(enabled.values_list("project_id", "cycle_auto_transfer_target"))
    if not targets:
        return [], targets
    cycles = (
        Cycle.objects.filter(
            project_id__in=targets.keys(),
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
