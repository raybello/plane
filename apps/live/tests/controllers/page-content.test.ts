/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { once } from "node:events";
import type { Server } from "node:http";
import type { AddressInfo } from "node:net";
import { HocuspocusProvider } from "@hocuspocus/provider";
import { Hocuspocus } from "@hocuspocus/server";
import express from "express";
import { WebSocketServer } from "ws";
import * as Y from "yjs";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { registerController } from "@plane/decorators";
import { getBinaryDataFromDocumentEditorHTMLString } from "@plane/editor/server";
import type { TDocumentPayload } from "@plane/types";

const SECRET = "test-live-secret";
const OPEN_PAGE = "11111111-1111-4111-8111-111111111111";
const CLOSED_PAGE = "22222222-2222-4222-8222-222222222222";
const VIEWED_PAGE = "33333333-3333-4333-8333-333333333333";
const TITLED_PAGE = "44444444-4444-4444-8444-444444444444";

vi.mock("@/env", () => ({ env: { LIVE_SERVER_SECRET_KEY: "test-live-secret", API_BASE_URL: "http://api.test" } }));

// Only the API boundary is replaced; Plane's codecs, persistence and title hooks run unchanged.
const api = vi.hoisted(() => ({
  saved: new Map<string, Uint8Array>(),
  html: new Map<string, string>(),
  titles: new Map<string, string>(),
}));
vi.mock("@/services/page/handler", () => ({
  getPageService: (_type: string, context: { cookie: string }) => ({
    fetchDescriptionBinary: (id: string) => Promise.resolve(api.saved.get(id) ?? new Uint8Array()),
    fetchDetails: () => Promise.resolve({ name: "Page" }),
    updateDescriptionBinary: (id: string, payload: TDocumentPayload) => {
      if (!context.cookie) return Promise.reject(new Error("Cookie is required."));
      api.saved.set(id, Buffer.from(payload.description_binary!, "base64"));
      api.html.set(id, payload.description_html!);
      return Promise.resolve();
    },
    updatePageProperties: (id: string, { data }: { data: { name: string } }) => {
      api.titles.set(id, data.name);
      return Promise.resolve();
    },
  }),
}));

const { Database } = await import("@/extensions/database");
const { TitleSyncExtension } = await import("@/extensions/title-sync");
const { PageContentController } = await import("@/controllers/page-content.controller");
const { bodyParsers } = await import("@/lib/body-parsers");

const seed = (pageId: string, html: string, title = "Page") =>
  api.saved.set(pageId, getBinaryDataFromDocumentEditorHTMLString(html, title));

const bodyOf = (document: Y.Doc) => document.getXmlFragment("default").toJSON();
const count = (text: string, part: string) => text.split(part).length - 1;

describe("pushing an API page edit into open editors", () => {
  let collab: Hocuspocus;
  let socket: WebSocketServer;
  let http: Server;
  let wsUrl: string;
  let baseUrl: string;
  const providers: HocuspocusProvider[] = [];

  const open = async (pageId: string, token = "editor") => {
    const document = new Y.Doc();
    const provider = new HocuspocusProvider({ url: wsUrl, name: pageId, document, token });
    providers.push(provider);
    await vi.waitFor(() => expect(provider.isSynced).toBe(true), { timeout: 10_000 });
    return { document, provider };
  };

  const closeAll = async () => {
    const names = providers.map((provider) => provider.configuration.name);
    for (const provider of providers.splice(0)) provider.destroy();
    await vi.waitFor(() => expect(names.every((name) => !collab.documents.has(name))).toBe(true), {
      timeout: 10_000,
    });
  };

  const push = (pageId: string, body: unknown, secret = SECRET) =>
    fetch(`${baseUrl}/documents/${pageId}/content`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "live-server-secret-key": secret },
      body: JSON.stringify(body),
    });

  const savedBody = (pageId: string) => {
    const doc = new Y.Doc();
    Y.applyUpdate(doc, api.saved.get(pageId)!);
    const body = doc.getXmlFragment("default").toJSON();
    doc.destroy();
    return body;
  };

  beforeAll(async () => {
    collab = new Hocuspocus({
      quiet: true,
      debounce: 20,
      maxDebounce: 100,
      onAuthenticate: ({ token, connectionConfig }) => {
        connectionConfig.readOnly = token === "viewer";
        return Promise.resolve({
          documentType: "project_page",
          workspaceSlug: "w",
          projectId: "p",
          userId: token,
          cookie: `session=${token}`,
        });
      },
      extensions: [new Database(), new TitleSyncExtension()],
    });
    socket = new WebSocketServer({ host: "127.0.0.1", port: 0 });
    socket.on("connection", (ws, request) => collab.handleConnection(ws, request));
    await once(socket, "listening");
    wsUrl = `ws://127.0.0.1:${(socket.address() as AddressInfo).port}`;

    // The server's own body parsers, mounted under the same base path as production.
    const app = express();
    app.use(bodyParsers());
    const router = express.Router();
    registerController(router, PageContentController, [collab]);
    app.use("/live", router);
    http = app.listen(0);
    await once(http, "listening");
    baseUrl = `http://127.0.0.1:${(http.address() as AddressInfo).port}/live`;
  });

  afterAll(async () => {
    for (const provider of providers) provider.destroy();
    for (const client of socket.clients) client.terminate();
    await new Promise<void>((resolve) => socket.close(() => resolve()));
    await new Promise<void>((resolve) => http.close(() => resolve()));
  });

  beforeEach(() => {
    api.html.clear();
  });

  it("refuses callers without the live server secret", async () => {
    expect((await push(OPEN_PAGE, { description_html: "<p>x</p>" }, "wrong")).status).toBe(401);
  });

  it("rejects a bad page id or an empty edit", async () => {
    expect((await push("not-a-page", { description_html: "<p>x</p>" })).status).toBe(400);
    expect((await push(OPEN_PAGE, {})).status).toBe(400);
  });

  // What the API does: send the stored editor document, save the one that comes back.
  const apiEdit = async (pageId: string, edit: Record<string, string>) => {
    const stored = api.saved.get(pageId);
    const response = await push(pageId, {
      ...edit,
      description_binary: stored ? Buffer.from(stored).toString("base64") : null,
      current_html: "<p>Saved HTML</p>",
      current_name: "Page",
    });
    expect(response.status).toBe(200);
    const result = (await response.json()) as { live: boolean; description_binary: string; description_html: string };
    api.saved.set(pageId, Buffer.from(result.description_binary, "base64"));
    api.html.set(pageId, result.description_html);
    return result;
  };

  it("edits a closed page on top of its history, so a browser's old copy merges without repeating text", async () => {
    seed(CLOSED_PAGE, "<p>Old index text</p>");
    // A browser opens the page and keeps its copy (the editor stores it in IndexedDB) after closing.
    const browser = await open(CLOSED_PAGE);
    expect(bodyOf(browser.document)).toContain("Old index text");
    await closeAll();
    const keptCopy = browser.document;

    for (let edit = 1; edit <= 3; edit++) {
      // oxlint-disable-next-line no-await-in-loop -- each edit builds on the one before
      const result = await apiEdit(CLOSED_PAGE, { description_html: `<p>Rewrite ${edit}</p>` });
      expect(result.live).toBe(false);
      expect(result.description_html).toContain(`Rewrite ${edit}`);
      expect(collab.documents.has(CLOSED_PAGE)).toBe(false);
    }

    // The browser comes back with its old copy; the merge must not bring the old text back.
    const provider = new HocuspocusProvider({ url: wsUrl, name: CLOSED_PAGE, document: keptCopy, token: "editor" });
    providers.push(provider);
    await vi.waitFor(() => expect(provider.isSynced).toBe(true), { timeout: 10_000 });
    await vi.waitFor(() => expect(bodyOf(keptCopy)).toContain("Rewrite 3"));
    expect(bodyOf(keptCopy)).not.toContain("Old index text");
    expect(count(bodyOf(keptCopy), "Rewrite")).toBe(1);
    await closeAll();
    expect(savedBody(CLOSED_PAGE)).not.toContain("Old index text");
    expect(count(savedBody(CLOSED_PAGE), "Rewrite 3")).toBe(1);
  });

  it("shows the edit in an open editor and keeps it when the editor saves and closes", async () => {
    seed(OPEN_PAGE, "<p>Old body typed in the browser</p>");
    const editor = await open(OPEN_PAGE);

    const result = await apiEdit(OPEN_PAGE, { description_html: "<p>Agent <strong>edit</strong></p>" });
    expect(result.live).toBe(true);
    expect(result.description_html).toContain("Agent <strong>edit</strong>");
    await vi.waitFor(() => expect(bodyOf(editor.document)).toContain("Agent"));
    expect(bodyOf(editor.document)).not.toContain("Old body");

    // The editor keeps typing after the edit; what it saves builds on the new body.
    const paragraph = editor.document.getXmlFragment("default").get(0) as Y.XmlElement;
    (paragraph.get(paragraph.length - 1) as Y.XmlText).insert(0, " more");
    await closeAll();
    expect(savedBody(OPEN_PAGE)).toContain("Agent");
    expect(savedBody(OPEN_PAGE)).not.toContain("Old body");
    expect(api.html.get(OPEN_PAGE)).toContain("more");
  });

  it("updates read-only viewers of an open page", async () => {
    seed(VIEWED_PAGE, "<p>Before</p>");
    const viewer = await open(VIEWED_PAGE, "viewer");
    expect((await apiEdit(VIEWED_PAGE, { description_html: "<p>After</p>" })).live).toBe(true);
    await vi.waitFor(() => expect(bodyOf(viewer.document)).toContain("After"));
    expect(bodyOf(viewer.document)).not.toContain("Before");
    await closeAll();
  });

  it("renames the title and leaves the body alone", async () => {
    seed(TITLED_PAGE, "<p>Body stays</p>", "Old title");
    const editor = await open(TITLED_PAGE);
    const result = await apiEdit(TITLED_PAGE, { name: "New title" });
    expect(result.description_html).toContain("Body stays");
    await vi.waitFor(() => expect(editor.document.getXmlFragment("title").toJSON()).toContain("New title"));
    expect(editor.document.getXmlFragment("title").toJSON()).not.toContain("Old title");
    expect(bodyOf(editor.document)).toContain("Body stays");
    await closeAll();
  });

  it("accepts a page far larger than the default 100kb body limit", async () => {
    const page = "66666666-6666-4666-8666-666666666666";
    const paragraphs = Array.from({ length: 2000 }, (_, i) => `<p>Paragraph ${i} of a long page.</p>`).join("");
    seed(page, paragraphs);
    const result = await apiEdit(page, { description_html: `${paragraphs}<p>Appended</p>` });
    expect(result.description_html).toContain("Appended");
    expect(result.description_html).toContain("Paragraph 1999");
  });

  it("builds a page that has no editor document yet from its saved HTML before editing it", async () => {
    const page = "55555555-5555-4555-8555-555555555555";
    const result = await apiEdit(page, { name: "Renamed" });
    expect(result.description_html).toContain("Saved HTML");
  });
});
