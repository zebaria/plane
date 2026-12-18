/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";

import { APIService } from "@/services/api.service";

/** Where cycle auto-transfer sends an ended cycle's incomplete work items. */
export type TCycleAutoTransferTarget = "next_cycle" | "default_state";

/** Our per-project automation settings (the plane.features Django app). */
export type TProjectAutomationSettings = {
  project: string;
  cycle_auto_transfer: boolean;
  cycle_auto_transfer_target: TCycleAutoTransferTarget;
  updated_at: string | null;
};

export class FeaturesService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  private settingsUrl(workspaceSlug: string, projectId: string): string {
    return `/api/workspaces/${workspaceSlug}/projects/${projectId}/features/automation-settings/`;
  }

  async getAutomationSettings(workspaceSlug: string, projectId: string): Promise<TProjectAutomationSettings> {
    const response = await this.get(this.settingsUrl(workspaceSlug, projectId));
    return response?.data;
  }

  async updateAutomationSettings(
    workspaceSlug: string,
    projectId: string,
    data: Partial<Pick<TProjectAutomationSettings, "cycle_auto_transfer" | "cycle_auto_transfer_target">>
  ): Promise<TProjectAutomationSettings> {
    const response = await this.patch(this.settingsUrl(workspaceSlug, projectId), data);
    return response?.data;
  }
}
