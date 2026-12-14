/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { ReactNode } from "react";
import { CloseOutline } from "@makeplane/propel/icons";

/** 16px on touch screens so iOS Safari doesn't zoom into the field on focus. */
export const developmentFieldClassName =
  "h-8 w-full min-w-0 rounded-md border border-subtle bg-layer-2 px-2.5 text-body-xs-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none pointer-coarse:h-10 pointer-coarse:text-[16px]";

/** Inline card that hosts a Development form (create branch, link pull request). */
export function DevelopmentFormPanel({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-subtle bg-layer-1 p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-caption-md-medium text-primary">{title}</span>
        <button
          type="button"
          aria-label="Close"
          onClick={onClose}
          className="-m-1 rounded-sm p-1 text-tertiary hover:bg-layer-2 hover:text-primary pointer-coarse:p-1.5"
        >
          <CloseOutline className="size-3.5" />
        </button>
      </div>
      {children}
    </div>
  );
}
