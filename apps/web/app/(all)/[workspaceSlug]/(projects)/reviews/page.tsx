/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
// components
import { PageHead } from "@/components/core/page-title";
import { GitHubReviewsView } from "@/components/integrations/github/reviews-view";
// hooks
import { useWorkspace } from "@/hooks/store/use-workspace";
import type { Route } from "./+types/page";

function WorkspaceReviewsPage({ params }: Route.ComponentProps) {
  const { workspaceSlug } = params;
  const { currentWorkspace } = useWorkspace();
  const pageTitle = currentWorkspace?.name ? `${currentWorkspace.name} - Reviews` : "Reviews";

  return (
    <>
      <PageHead title={pageTitle} />
      <GitHubReviewsView workspaceSlug={workspaceSlug} />
    </>
  );
}

export default observer(WorkspaceReviewsPage);
