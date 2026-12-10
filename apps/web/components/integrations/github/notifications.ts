/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type {
  TNotificationContentDetails,
  TNotificationFieldData,
} from "@/components/workspace-notifications/sidebar/notification-card/content";

/**
 * Renders inbox notifications emitted by `plane.integrations.github.notifications`
 * (`field: "github"`, `new_value`: action phrase, `old_value`: PR reference like `org/repo#12`).
 */
export const githubNotificationContent = ({
  newValue,
  oldValue,
}: TNotificationFieldData): TNotificationContentDetails => ({
  action: newValue || "updated pull request",
  value: oldValue || null,
  showConnector: false,
});
