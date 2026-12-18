# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from .views import ProjectAutomationSettingsEndpoint

# Mounted under /api/ by plane.urls. Paths sit under /features/ so they can never
# collide with a route upstream adds.
urlpatterns = [
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/features/automation-settings/",
        ProjectAutomationSettingsEndpoint.as_view(),
        name="features-project-automation-settings",
    ),
]
