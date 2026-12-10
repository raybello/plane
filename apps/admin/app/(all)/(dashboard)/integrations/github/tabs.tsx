/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { Link } from "react-router";
import { cn } from "@plane/utils";

const TABS = [
  { key: "setup" as const, label: "App setup", to: "/integrations/github" },
  { key: "health" as const, label: "Health", to: "/integrations/github/health" },
];

export function GitHubAdminTabs({ active }: { active: "setup" | "health" }) {
  return (
    <nav aria-label="GitHub integration pages" className="mb-6 flex gap-1 border-b border-subtle">
      {TABS.map((tab) => (
        <Link
          key={tab.key}
          to={tab.to}
          aria-current={active === tab.key ? "page" : undefined}
          className={cn(
            "-mb-px border-b-2 px-3 py-2 text-body-sm-medium transition-colors",
            active === tab.key
              ? "border-accent-strong text-primary"
              : "border-transparent text-tertiary hover:text-primary"
          )}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
