/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import express from "express";
import type { RequestHandler } from "express";

// API page edits carry the page's whole editor document, far larger than the default 100kb.
const PAGE_CONTENT_PATH = /\/documents\/[^/]+\/content\/?$/;
const pageContentJson = express.json({ limit: "25mb" });

// Matched on the full path, so it holds under any LIVE_BASE_PATH prefix. A path passed to
// app.use() only matches when it starts the URL, which "/live/documents/..." does not.
const largePageContentJson: RequestHandler = (req, res, next) =>
  PAGE_CONTENT_PATH.test(req.path) ? pageContentJson(req, res, next) : next();

export const bodyParsers = (): RequestHandler[] => [
  largePageContentJson,
  express.json(),
  express.urlencoded({ extended: true }),
];
