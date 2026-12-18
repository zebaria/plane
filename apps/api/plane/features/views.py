# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.views import BaseAPIView
from plane.db.models import Project
from plane.features.models import ProjectAutomationSettings
from plane.features.serializers import ProjectAutomationSettingsSerializer


class ProjectAutomationSettingsEndpoint(BaseAPIView):
    """Our per-project automation settings. Any member reads them; only admins change them."""

    def _project(self, slug, project_id):
        return Project.objects.filter(workspace__slug=slug, pk=project_id, archived_at__isnull=True).first()

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def get(self, request, slug, project_id):
        project = self._project(slug, project_id)
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
        settings_row = ProjectAutomationSettings.objects.filter(project=project).first()
        if settings_row is None:
            # No row yet: every automation is off
            settings_row = ProjectAutomationSettings(project=project)
        return Response(ProjectAutomationSettingsSerializer(settings_row).data, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    def patch(self, request, slug, project_id):
        project = self._project(slug, project_id)
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
        settings_row, _ = ProjectAutomationSettings.objects.get_or_create(
            project=project, defaults={"workspace_id": project.workspace_id}
        )
        serializer = ProjectAutomationSettingsSerializer(settings_row, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_200_OK)
