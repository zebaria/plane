# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db import models
from django.utils import timezone

from plane.db.models import BaseModel


class CycleTransferTarget(models.TextChoices):
    # The project's next cycle; falls back to the default state when there is none
    NEXT_CYCLE = "next_cycle", "Next cycle"
    # Out of the cycle, into the project's default state
    DEFAULT_STATE = "default_state", "Default state"


class ProjectAutomationSettings(BaseModel):
    """Per-project settings for our automations, kept beside upstream's Project.

    A row exists only once an admin has saved a setting; no row means every
    automation is off.
    """

    project = models.OneToOneField("db.Project", on_delete=models.CASCADE, related_name="automation_settings")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="project_automation_settings")
    cycle_auto_transfer = models.BooleanField(default=False)
    cycle_auto_transfer_target = models.CharField(
        max_length=32, choices=CycleTransferTarget.choices, default=CycleTransferTarget.NEXT_CYCLE
    )
    # When cycle auto-transfer was last turned on. Only cycles ending after this are
    # transferred, so turning it on doesn't sweep every cycle that ever ended.
    cycle_auto_transfer_enabled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "features_project_automation_settings"

    def save(self, *args, **kwargs):
        self.workspace_id = self.project.workspace_id
        if self.cycle_auto_transfer and self.cycle_auto_transfer_enabled_at is None:
            self.cycle_auto_transfer_enabled_at = timezone.now()
        elif not self.cycle_auto_transfer:
            self.cycle_auto_transfer_enabled_at = None
        super().save(*args, **kwargs)


class CycleAutoTransfer(BaseModel):
    """One row per ended cycle the auto-transfer has handled, so it runs once per cycle."""

    cycle = models.OneToOneField("db.Cycle", on_delete=models.CASCADE, related_name="auto_transfer")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="cycle_auto_transfers")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="cycle_auto_transfers")
    target = models.CharField(max_length=32, choices=CycleTransferTarget.choices)
    # The cycle the items moved to; null when they went to the default state
    to_cycle = models.ForeignKey(
        "db.Cycle", on_delete=models.SET_NULL, null=True, blank=True, related_name="auto_transfers_in"
    )
    transferred_count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "features_cycle_auto_transfer"
