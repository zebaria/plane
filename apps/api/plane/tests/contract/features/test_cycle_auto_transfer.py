# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Cycle auto-transfer (plane.features): when a cycle ends, its incomplete work items
move on by themselves, to the next cycle or out to the project's default state."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from plane.db.models import Cycle, CycleIssue, Issue, Project, ProjectMember, State, WorkspaceMember
from plane.features.cycle_auto_transfer import run_cycle_auto_transfer
from plane.features.models import CycleAutoTransfer, CycleTransferTarget, ProjectAutomationSettings
from plane.features.tasks import cycle_auto_transfer
from plane.tests.factories import UserFactory

ACTIVITY = "plane.features.cycle_auto_transfer.issue_activity"
UPSTREAM_ACTIVITY = "plane.utils.cycle_transfer_issues.issue_activity"


@pytest.fixture
def project(db, workspace, create_user):
    project = Project.objects.create(
        name="Rollover", identifier="ROL", workspace=workspace, created_by=create_user, cycle_view=True
    )
    ProjectMember.objects.create(project=project, member=create_user, role=20, is_active=True)
    return project


@pytest.fixture
def states(project):
    def make(name, group, default=False):
        return State.objects.create(
            name=name, group=group, project=project, workspace=project.workspace, default=default
        )

    return {
        "backlog": make("Backlog", "backlog", default=True),
        "todo": make("Todo", "unstarted"),
        "doing": make("Doing", "started"),
        "done": make("Done", "completed"),
        "cancelled": make("Cancelled", "cancelled"),
    }


def _cycle(project, user, name, start_days, end_days):
    now = timezone.now()
    return Cycle.objects.create(
        name=name,
        project=project,
        workspace=project.workspace,
        owned_by=user,
        start_date=now + timedelta(days=start_days),
        end_date=now + timedelta(days=end_days),
    )


def _issue(project, cycle, state, name):
    issue = Issue.objects.create(name=name, project=project, workspace=project.workspace, state=state)
    CycleIssue.objects.create(issue=issue, cycle=cycle, project=project, workspace=project.workspace)
    return issue


def _enable(project, target=CycleTransferTarget.NEXT_CYCLE, enabled_days_ago=30):
    """Turn auto-transfer on, backdated so the fixture cycles count as ending after it."""
    row = ProjectAutomationSettings.objects.create(
        project=project, workspace=project.workspace, cycle_auto_transfer=True, cycle_auto_transfer_target=target
    )
    ProjectAutomationSettings.objects.filter(pk=row.pk).update(
        cycle_auto_transfer_enabled_at=timezone.now() - timedelta(days=enabled_days_ago)
    )
    return row


def _cycle_of(issue):
    return CycleIssue.objects.filter(issue=issue).values_list("cycle_id", flat=True).first()


@pytest.fixture
def sprint(project, create_user, states):
    """An ended cycle holding one item of each state group."""
    ended = _cycle(project, create_user, "Sprint 1", -14, -1)
    items = {group: _issue(project, ended, state, f"{group} item") for group, state in states.items()}
    return ended, items


@pytest.mark.contract
@pytest.mark.django_db
class TestCycleAutoTransfer:
    def test_moves_incomplete_items_to_next_cycle(self, project, create_user, sprint):
        ended, items = sprint
        next_cycle = _cycle(project, create_user, "Sprint 2", 0, 13)
        later = _cycle(project, create_user, "Sprint 3", 14, 27)
        _enable(project)

        with mock.patch(UPSTREAM_ACTIVITY):
            assert run_cycle_auto_transfer() == 1

        for group in ("backlog", "todo", "doing"):
            assert _cycle_of(items[group]) == next_cycle.id, group
        for group in ("done", "cancelled"):
            assert _cycle_of(items[group]) == ended.id, group
        record = CycleAutoTransfer.objects.get(cycle=ended)
        assert record.to_cycle_id == next_cycle.id
        assert record.target == CycleTransferTarget.NEXT_CYCLE
        assert record.transferred_count == 3
        assert later.issue_cycle.count() == 0
        # Upstream's transfer froze the ended cycle's progress, as a manual transfer does
        ended.refresh_from_db()
        assert ended.progress_snapshot

    def test_no_next_cycle_falls_back_to_default_state(
        self, project, states, sprint, django_capture_on_commit_callbacks
    ):
        ended, items = sprint
        _enable(project)

        with mock.patch(ACTIVITY) as activity, django_capture_on_commit_callbacks(execute=True):
            assert run_cycle_auto_transfer() == 1

        for group in ("todo", "doing"):
            items[group].refresh_from_db()
            assert _cycle_of(items[group]) is None, group
            assert items[group].state_id == states["backlog"].id, group
        assert _cycle_of(items["done"]) == ended.id
        record = CycleAutoTransfer.objects.get(cycle=ended)
        assert record.target == CycleTransferTarget.DEFAULT_STATE
        assert record.to_cycle_id is None
        assert record.transferred_count == 3
        assert activity.delay.call_args.kwargs["type"] == "cycle.activity.deleted"

    def test_default_state_target_skips_the_next_cycle(self, project, create_user, states, sprint):
        ended, items = sprint
        next_cycle = _cycle(project, create_user, "Sprint 2", 0, 13)
        _enable(project, CycleTransferTarget.DEFAULT_STATE)

        with mock.patch(ACTIVITY):
            run_cycle_auto_transfer()

        assert _cycle_of(items["doing"]) is None
        assert next_cycle.issue_cycle.count() == 0

    def test_runs_once_per_cycle(self, project, create_user, sprint):
        _cycle(project, create_user, "Sprint 2", 0, 13)
        _enable(project)

        with mock.patch(UPSTREAM_ACTIVITY):
            assert run_cycle_auto_transfer() == 1
            assert run_cycle_auto_transfer() == 0
        assert CycleAutoTransfer.objects.count() == 1

    def test_skips_projects_without_it(self, project, create_user, sprint):
        ended, items = sprint
        ProjectAutomationSettings.objects.create(project=project, workspace=project.workspace)

        assert run_cycle_auto_transfer() == 0
        assert _cycle_of(items["doing"]) == ended.id

    def test_skips_projects_with_cycles_off(self, project, sprint):
        ended, items = sprint
        _enable(project)
        Project.objects.filter(pk=project.pk).update(cycle_view=False)

        assert run_cycle_auto_transfer() == 0
        assert _cycle_of(items["doing"]) == ended.id

    def test_leaves_running_and_archived_cycles(self, project, create_user, states):
        running = _cycle(project, create_user, "Now", -3, 10)
        archived = _cycle(project, create_user, "Old", -30, -16)
        Cycle.objects.filter(pk=archived.pk).update(archived_at=timezone.now())
        running_item = _issue(project, running, states["doing"], "running")
        archived_item = _issue(project, archived, states["doing"], "archived")
        _enable(project)

        assert run_cycle_auto_transfer() == 0
        assert _cycle_of(running_item) == running.id
        assert _cycle_of(archived_item) == archived.id

    def test_skips_cycles_that_ended_before_it_was_turned_on(self, project, create_user, sprint):
        ended, items = sprint
        _cycle(project, create_user, "Sprint 2", 0, 13)
        # The sprint ended a day ago; auto-transfer was turned on an hour ago
        ProjectAutomationSettings.objects.create(project=project, workspace=project.workspace, cycle_auto_transfer=True)

        assert run_cycle_auto_transfer() == 0
        assert _cycle_of(items["doing"]) == ended.id

    def test_enabled_at_follows_the_toggle(self, project):
        row = ProjectAutomationSettings.objects.create(project=project, workspace=project.workspace)
        assert row.cycle_auto_transfer_enabled_at is None
        row.cycle_auto_transfer = True
        row.save()
        first = row.cycle_auto_transfer_enabled_at
        assert first is not None
        row.cycle_auto_transfer_target = CycleTransferTarget.DEFAULT_STATE
        row.save()
        assert row.cycle_auto_transfer_enabled_at == first
        row.cycle_auto_transfer = False
        row.save()
        assert row.cycle_auto_transfer_enabled_at is None

    def test_failed_transfer_is_retried(self, project, create_user, sprint):
        ended, items = sprint
        _cycle(project, create_user, "Sprint 2", 0, 13)
        _enable(project)

        failing = {"success": False, "error": "boom"}
        with mock.patch("plane.features.cycle_auto_transfer.transfer_cycle_issues", return_value=failing):
            assert run_cycle_auto_transfer() == 0
        assert not CycleAutoTransfer.objects.filter(cycle=ended).exists()
        assert _cycle_of(items["doing"]) == ended.id

        with mock.patch(UPSTREAM_ACTIVITY):
            assert run_cycle_auto_transfer() == 1
        assert CycleAutoTransfer.objects.filter(cycle=ended).exists()

    def test_no_default_state_leaves_items_in_cycle(self, project, sprint):
        ended, items = sprint
        _enable(project, CycleTransferTarget.DEFAULT_STATE)

        with (
            mock.patch("plane.features.cycle_auto_transfer.default_state_for", return_value=None),
            mock.patch(ACTIVITY) as activity,
        ):
            assert run_cycle_auto_transfer() == 0
        assert _cycle_of(items["doing"]) == ended.id
        assert not CycleAutoTransfer.objects.filter(cycle=ended).exists()
        activity.delay.assert_not_called()

    def test_task_swallows_errors(self, project, sprint):
        _enable(project)
        with mock.patch("plane.features.tasks.run_cycle_auto_transfer", side_effect=RuntimeError("boom")):
            assert cycle_auto_transfer() == 0


SETTINGS_URL = "/api/workspaces/{slug}/projects/{project_id}/features/automation-settings/"


@pytest.fixture
def member_client(workspace, project):
    """A project MEMBER (15) who is a plain workspace member, not an admin."""
    user = UserFactory()
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=15)
    ProjectMember.objects.create(project=project, member=user, workspace=workspace, role=15, is_active=True)
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.mark.contract
@pytest.mark.django_db
class TestAutomationSettingsEndpoint:
    def _url(self, workspace, project):
        return SETTINGS_URL.format(slug=workspace.slug, project_id=project.id)

    def test_get_defaults_to_off(self, session_client, workspace, project):
        response = session_client.get(self._url(workspace, project))
        assert response.status_code == status.HTTP_200_OK, response.data
        assert response.data["cycle_auto_transfer"] is False
        assert response.data["cycle_auto_transfer_target"] == CycleTransferTarget.NEXT_CYCLE
        assert not ProjectAutomationSettings.objects.filter(project=project).exists()

    def test_admin_patch_saves(self, session_client, workspace, project):
        response = session_client.patch(
            self._url(workspace, project),
            {"cycle_auto_transfer": True, "cycle_auto_transfer_target": "default_state"},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK, response.data
        row = ProjectAutomationSettings.objects.get(project=project)
        assert row.cycle_auto_transfer is True
        assert row.cycle_auto_transfer_target == CycleTransferTarget.DEFAULT_STATE
        assert row.workspace_id == workspace.id

    def test_patch_rejects_unknown_target(self, session_client, workspace, project):
        response = session_client.patch(
            self._url(workspace, project), {"cycle_auto_transfer_target": "somewhere"}, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_member_cannot_patch(self, member_client, workspace, project):
        # The workspace owner counts as a project admin upstream, so use a plain member
        response = member_client.patch(self._url(workspace, project), {"cycle_auto_transfer": True}, format="json")
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not ProjectAutomationSettings.objects.filter(project=project).exists()

    def test_member_can_read(self, member_client, workspace, project):
        response = member_client.get(self._url(workspace, project))
        assert response.status_code == status.HTTP_200_OK

    def test_non_member_cannot_read(self, workspace, project):
        outsider = UserFactory()
        WorkspaceMember.objects.create(workspace=workspace, member=outsider, role=15)
        client = APIClient()
        client.force_authenticate(user=outsider)
        assert client.get(self._url(workspace, project)).status_code == status.HTTP_403_FORBIDDEN
