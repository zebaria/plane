# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from rest_framework import serializers

from plane.features.models import ProjectAutomationSettings


class ProjectAutomationSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectAutomationSettings
        fields = ["project", "cycle_auto_transfer", "cycle_auto_transfer_target", "updated_at"]
        read_only_fields = ["project", "updated_at"]
