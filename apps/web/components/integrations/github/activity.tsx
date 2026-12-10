/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { GitPullRequestOutline } from "@makeplane/propel/icons";
// components
import { IssueActivityBlockComponent } from "@/components/issues/issue-detail/issue-activity/activity/actions/helpers/activity-block";
// hooks
import { useIssueDetail } from "@/hooks/store/use-issue-detail";

type Props = { activityId: string; ends: "top" | "bottom" | undefined };

/** Activity rows written by the GitHub integration (field "github"): "linked pull request #12 in org/repo". */
export const IssueGitHubActivity = observer(function IssueGitHubActivity({ activityId, ends }: Props) {
  const {
    activity: { getActivityById },
  } = useIssueDetail();
  const activity = getActivityById(activityId);
  if (!activity) return null;

  const url = activity.verb === "linked" ? activity.new_value : activity.old_value;
  const text = activity.comment || `${activity.verb} a GitHub item`;

  return (
    <IssueActivityBlockComponent
      icon={<GitPullRequestOutline width={14} height={14} className="text-secondary" aria-hidden="true" />}
      activityId={activityId}
      ends={ends}
    >
      {url ? (
        <a href={url} target="_blank" rel="noopener noreferrer" className="hover:underline">
          {text}
        </a>
      ) : (
        <span>{text}</span>
      )}
      .
    </IssueActivityBlockComponent>
  );
});
