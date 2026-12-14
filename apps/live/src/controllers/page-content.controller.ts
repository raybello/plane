/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { Hocuspocus } from "@hocuspocus/server";
import type { Request, Response } from "express";
import { z } from "zod";
import { Controller, Middleware, Post } from "@plane/decorators";
import { logger } from "@plane/logger";
import { requireSecretKey } from "@/lib/auth-middleware";
import { applyPageContent } from "@/lib/apply-page-content";

const pageContentSchema = z
  .object({
    description_html: z.string().optional(),
    name: z.string().optional(),
    description_binary: z.string().nullish(),
    current_html: z.string().nullish(),
    current_name: z.string().nullish(),
  })
  .refine((body) => body.description_html !== undefined || body.name !== undefined, {
    message: "Pass description_html, name or both.",
  });

const pageIdSchema = z.uuid();

/**
 * Turns a page edit made through the API into an edit of the page's editor document (see applyPageContent).
 * The API saves the document this returns, and refuses the edit when this fails.
 */
@Controller("/documents")
export class PageContentController {
  [key: string]: unknown;
  private readonly hocusPocusServer: Hocuspocus;

  constructor(hocusPocusServer: Hocuspocus) {
    this.hocusPocusServer = hocusPocusServer;
  }

  // Only the API calls this, right after it saves a page edit.
  @Post("/:pageId/content")
  @Middleware(requireSecretKey)
  async replaceContent(req: Request, res: Response) {
    const pageId = pageIdSchema.safeParse(req.params.pageId);
    const body = pageContentSchema.safeParse(req.body);
    if (!pageId.success || !body.success) {
      return res.status(400).json({ message: body.success ? "Invalid page id." : body.error.issues[0].message });
    }
    try {
      const result = applyPageContent(this.hocusPocusServer, pageId.data, body.data);
      return res.status(200).json(result);
    } catch (error) {
      logger.error("PAGE_CONTENT_CONTROLLER: Failed to apply the page edit", error);
      return res.status(500).json({ message: "Internal server error." });
    }
  }
}
