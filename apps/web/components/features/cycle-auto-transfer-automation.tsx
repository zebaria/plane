/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useMemo } from "react";
import { observer } from "mobx-react";
import useSWR from "swr";
// plane imports
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { cn } from "@plane/utils";
import { Switch } from "@makeplane/propel/components/switch";
import { Select } from "@plane/blocks/select";
import { Loader } from "@plane/blocks/skeleton";
import { setToast } from "@plane/blocks/toast";
import { AutomationPanel, AutomationPanelRow } from "@/components/automation/automation-panel";
import { SettingsBoxedControlItem } from "@/components/settings/boxed-control-item";
// hooks
import { useProject } from "@/hooks/store/use-project";
import { useUserPermissions } from "@/hooks/store/user";
// services
import { FeaturesService } from "@/services/features.service";
import type { TCycleAutoTransferTarget, TProjectAutomationSettings } from "@/services/features.service";

const featuresService = new FeaturesService();

const settingsKey = (workspaceSlug: string, projectId: string) =>
  `FEATURES_AUTOMATION_SETTINGS_${workspaceSlug}_${projectId}`;

type TTargetOption = {
  id: TCycleAutoTransferTarget;
  label: string;
};

type Props = {
  workspaceSlug: string;
  projectId: string;
};

/** Settings for cycle auto-transfer: when a cycle ends, move its incomplete work items on. */
export const CycleAutoTransferAutomation = observer(function CycleAutoTransferAutomation(props: Props) {
  const { workspaceSlug, projectId } = props;
  // store hooks
  const { currentProjectDetails } = useProject();
  const { allowPermissions } = useUserPermissions();
  const { t } = useTranslation();

  const key = settingsKey(workspaceSlug, projectId);
  const { data: settings, mutate } = useSWR(key, () => featuresService.getAutomationSettings(workspaceSlug, projectId));

  const isAdmin = allowPermissions([EUserPermissions.ADMIN], EUserPermissionsLevel.PROJECT, workspaceSlug, projectId);

  const targetOptions = useMemo<TTargetOption[]>(
    () => [
      { id: "next_cycle", label: t("features.cycle_auto_transfer.target.next_cycle") },
      { id: "default_state", label: t("features.cycle_auto_transfer.target.default_state") },
    ],
    [t]
  );

  const update = async (
    data: Partial<Pick<TProjectAutomationSettings, "cycle_auto_transfer" | "cycle_auto_transfer_target">>
  ) => {
    if (!settings) return;
    // Show the change at once and roll back if the save fails
    const optimistic = { ...settings, ...data };
    try {
      await mutate(featuresService.updateAutomationSettings(workspaceSlug, projectId, data), {
        optimisticData: optimistic,
        rollbackOnError: true,
        revalidate: false,
      });
    } catch {
      setToast({
        type: "error",
        title: t("features.cycle_auto_transfer.save_error.title"),
        message: t("features.cycle_auto_transfer.save_error.message"),
      });
    }
  };

  // Cycles turned off for this project: the automation has nothing to act on
  if (currentProjectDetails && !currentProjectDetails.cycle_view) return null;

  const enabled = settings?.cycle_auto_transfer ?? false;
  const selectedTarget = targetOptions.find((option) => option.id === settings?.cycle_auto_transfer_target) ?? null;

  return (
    <div>
      <SettingsBoxedControlItem
        title={t("features.cycle_auto_transfer.title")}
        description={t("features.cycle_auto_transfer.description")}
        className={cn({ "rounded-b-none": enabled })}
        control={
          <Switch
            size="md"
            checked={enabled}
            onCheckedChange={() => void update({ cycle_auto_transfer: !enabled })}
            disabled={!isAdmin || !settings}
            aria-label={t("features.cycle_auto_transfer.title")}
          />
        }
      />
      {settings ? (
        <AutomationPanel isOpen={enabled}>
          <AutomationPanelRow label={t("features.cycle_auto_transfer.target.label")}>
            <Select<TTargetOption>
              getValues={() => targetOptions}
              value={selectedTarget}
              onChange={(id) => void update({ cycle_auto_transfer_target: id as TCycleAutoTransferTarget })}
              getOptionValue={(option) => option.id}
              getOptionLabel={(option) => option.label}
              showSearch={false}
              pinSelected={false}
              disabled={!isAdmin}
            >
              <Select.Trigger variant="select-md" disabled={!isAdmin}>
                <Select.Value />
              </Select.Trigger>
            </Select>
          </AutomationPanelRow>
        </AutomationPanel>
      ) : (
        <Loader className="mt-2">
          <Loader.Item height="50px" />
        </Loader>
      )}
    </div>
  );
});
