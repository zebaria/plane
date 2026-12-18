# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from celery.schedules import crontab
from django.apps import AppConfig

# Merged into celery beat's schedule by plane.celery. Beat uses the database
# scheduler, which copies this into django_celery_beat's tables at startup.
FEATURES_BEAT_SCHEDULE = {
    "features-cycle-auto-transfer": {
        "task": "plane.features.tasks.cycle_auto_transfer",
        # Hourly, so a cycle that ends mid-day moves on within the hour
        "schedule": crontab(minute=15),
    },
}


class FeaturesConfig(AppConfig):
    """Our own features on top of upstream Plane CE.

    Lives in its own Django app so upstream merges never touch it: our models,
    migrations, tasks and endpoints stay here, and upstream code is only called,
    never edited. See docs/FEATURES.md.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "plane.features"
    label = "features"
