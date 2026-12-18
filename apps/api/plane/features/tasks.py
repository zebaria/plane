# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Third party imports
from celery import shared_task

# Module imports
from plane.features.cycle_auto_transfer import run_cycle_auto_transfer
from plane.utils.exception_logger import log_exception


@shared_task
def cycle_auto_transfer():
    """Hourly via celery beat; see FEATURES_BEAT_SCHEDULE in plane.features.apps."""
    try:
        return run_cycle_auto_transfer()
    except Exception as e:
        log_exception(e)
        return 0
