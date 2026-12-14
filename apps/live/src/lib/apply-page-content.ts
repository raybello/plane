/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { Hocuspocus } from "@hocuspocus/server";
import * as Y from "yjs";
import {
  convertBase64StringToBinaryData,
  getAllDocumentFormatsFromDocumentEditorBinaryData,
  getBinaryDataFromDocumentEditorHTMLString,
} from "@plane/editor/server";

export type PageContent = {
  description_html?: string;
  name?: string;
  /** The page's stored editor document (base64), used when the page isn't open on this server. */
  description_binary?: string | null;
  /** The page's current HTML and name, used only when it has no stored editor document yet. */
  current_html?: string | null;
  current_name?: string | null;
};

export type ApplyPageContentResult = {
  /** true when the page was open here and the open editors received the edit */
  live: boolean;
  description_binary: string;
  description_html: string;
  description_json: object;
};

const replaceFragment = (target: Y.XmlFragment, source: Y.XmlFragment) => {
  if (target.length > 0) target.delete(0, target.length);
  target.insert(
    0,
    source.toArray().map((node) => (node as Y.XmlElement | Y.XmlText).clone())
  );
};

const applyTo = (document: Y.Doc, content: PageContent) => {
  const source = new Y.Doc();
  Y.applyUpdate(source, getBinaryDataFromDocumentEditorHTMLString(content.description_html ?? "<p></p>", content.name));
  // No transaction origin: in an open document Hocuspocus sends the change to the editors without storing it.
  document.transact(() => {
    if (content.description_html !== undefined) {
      replaceFragment(document.getXmlFragment("default"), source.getXmlFragment("default"));
    }
    if (content.name !== undefined) {
      replaceFragment(document.getXmlFragment("title"), source.getXmlFragment("title"));
    }
  });
  source.destroy();
};

/**
 * Applies an API edit to a page's editor document as a change on top of its history, and returns the result
 * for the API to save.
 *
 * Every browser that opened the page keeps its own copy of that document and merges it back on its next
 * visit. A document rebuilt from HTML has no shared history with those copies, so the merge keeps both the
 * old and the new text; an edit made on top of the history removes the old text everywhere instead.
 *
 * A page open on this server is edited in memory, so the open editors show the edit and never save their
 * older copy over it. Otherwise the stored document the API sent is edited.
 */
export const applyPageContent = (
  instance: Hocuspocus,
  pageId: string,
  content: PageContent
): ApplyPageContentResult => {
  const open = instance.documents.get(pageId);
  let document: Y.Doc;
  if (open) {
    document = open;
  } else {
    document = new Y.Doc();
    const stored = content.description_binary ? convertBase64StringToBinaryData(content.description_binary) : null;
    Y.applyUpdate(
      document,
      stored && stored.byteLength > 0
        ? new Uint8Array(stored)
        : // The live server builds a page with no stored document the same way when an editor first opens it.
          getBinaryDataFromDocumentEditorHTMLString(content.current_html ?? "<p></p>", content.current_name ?? "")
    );
  }
  try {
    applyTo(document, content);
    const { contentBinaryEncoded, contentHTML, contentJSON } = getAllDocumentFormatsFromDocumentEditorBinaryData(
      Y.encodeStateAsUpdate(document),
      true
    );
    return {
      live: Boolean(open),
      description_binary: contentBinaryEncoded,
      description_html: contentHTML,
      description_json: contentJSON,
    };
  } finally {
    if (!open) document.destroy();
  }
};
