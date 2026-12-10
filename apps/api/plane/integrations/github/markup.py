# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""GitHub Markdown <-> Plane HTML.

GitHub -> Plane uses GitHub's own renderer (POST /markdown, GFM mode with the
repo as context) so tables, task lists, autolinks and references render
exactly as on GitHub, then Plane's sanitiser. Plane -> GitHub converts the
editor's HTML with a small BeautifulSoup walker.
"""

import hashlib
import re
from typing import Callable, Optional

from bs4 import BeautifulSoup, NavigableString, Tag

from plane.utils.content_validator import validate_html_content

EMPTY_HTML = "<p></p>"


def html_hash(html: str) -> str:
    normalised = re.sub(r"\s+", " ", html or "").strip()
    return hashlib.sha256(normalised.encode()).hexdigest()[:32]


# --- GitHub -> Plane -------------------------------------------------------------


def _plane_task_lists(soup: BeautifulSoup, root) -> None:
    """GitHub task lists -> Plane's taskList/taskItem markup."""
    for ul in root.select("ul.contains-task-list"):
        ul.attrs = {"data-type": "taskList"}
        for li in ul.find_all("li", recursive=False):
            checkbox = li.find("input", attrs={"type": "checkbox"})
            checked = bool(checkbox and checkbox.has_attr("checked"))
            if checkbox:
                checkbox.decompose()
            li.attrs = {"data-type": "taskItem", "data-checked": "true" if checked else "false"}
            if not li.find("p"):
                paragraph = soup.new_tag("p")
                for child in list(li.contents):
                    paragraph.append(child.extract())
                li.append(paragraph)


def _plane_mentions(soup: BeautifulSoup, root, resolve_login: Optional[Callable[[str], Optional[str]]]) -> None:
    """@login links -> Plane user mentions for mapped users; others stay links to the GitHub profile."""
    if resolve_login is None:
        return
    for anchor in root.select("a.user-mention"):
        login = anchor.get_text().lstrip("@").strip()
        user_id = resolve_login(login) if login else None
        if user_id:
            mention = soup.new_tag("mention-component")
            mention.attrs = {"entity_identifier": str(user_id), "entity_name": "user_mention"}
            anchor.replace_with(mention)


def clean_github_html(html: str, resolve_login: Optional[Callable[[str], Optional[str]]] = None) -> str:
    soup = BeautifulSoup(html or "", "lxml")
    body = soup.body or soup
    _plane_mentions(soup, body, resolve_login)
    # Heading anchors and GitHub's octicon spans add nothing in Plane.
    for anchor in body.select("a.anchor, svg, span.octicon"):
        anchor.decompose()
    # Uses GitHub's classes, so it runs before they're stripped.
    _plane_task_lists(soup, body)
    for div in body.select("div.markdown-heading, div.highlight, div.snippet-clipboard-content"):
        div.unwrap()
    for tag in body.find_all(True):
        for attr in ("id", "class", "aria-hidden", "dir", "data-snippet-clipboard-copy-content"):
            if attr in tag.attrs:
                del tag.attrs[attr]
    html = "".join(str(child) for child in body.contents).strip() or EMPTY_HTML
    is_valid, _error, sanitized = validate_html_content(html)
    if not is_valid:
        return EMPTY_HTML
    return sanitized if sanitized is not None else html


def markdown_to_html(client, markdown: str, repo_full_name: Optional[str] = None, resolve_login=None) -> str:
    if not (markdown or "").strip():
        return EMPTY_HTML
    payload = {"text": markdown, "mode": "gfm"}
    if repo_full_name:
        payload["context"] = repo_full_name
    response = client.request("POST", "/markdown", json=payload)
    return clean_github_html(response.text, resolve_login)


# --- Plane -> GitHub -------------------------------------------------------------

INLINE = {"strong": "**", "b": "**", "em": "_", "i": "_", "s": "~~", "del": "~~", "strike": "~~"}


_MENTION_RESOLVER: list = [None]  # set for the duration of one html_to_markdown call


def _inline(node) -> str:
    if isinstance(node, NavigableString):
        return re.sub(r"\s+", " ", str(node))
    if not isinstance(node, Tag):
        return ""
    name = node.name
    inner = "".join(_inline(child) for child in node.children)
    if name in INLINE:
        mark = INLINE[name]
        return f"{mark}{inner.strip()}{mark}" if inner.strip() else ""
    if name == "code":
        text = node.get_text()
        fence = "``" if "`" in text else "`"
        return f"{fence}{text}{fence}"
    if name == "a":
        href = node.get("href", "")
        return f"[{inner.strip() or href}]({href})" if href else inner
    if name == "img":
        return f"![{node.get('alt', '')}]({node.get('src', '')})"
    if name == "br":
        return "  \n"
    if name == "mention-component":
        resolver = _MENTION_RESOLVER[0]
        text = resolver(node.get("entity_identifier", "")) if resolver else None
        return text or f"@{node.get('label') or 'someone'}"
    return inner


def _block(node, depth: int = 0) -> str:
    if isinstance(node, NavigableString):
        text = str(node).strip()
        return text + "\n\n" if text else ""
    if not isinstance(node, Tag):
        return ""
    name = node.name
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return f"{'#' * int(name[1])} {_inline(node).strip()}\n\n"
    if name == "p":
        text = _inline(node).strip()
        return f"{text}\n\n" if text else ""
    if name == "blockquote":
        inner = "".join(_block(child, depth) for child in node.children).strip()
        return "\n".join(f"> {line}" if line else ">" for line in inner.splitlines()) + "\n\n"
    if name == "pre":
        code = node.find("code")
        language = ""
        if code is not None:
            for cls in code.get("class", []) or []:
                if cls.startswith("language-"):
                    language = cls[len("language-") :]
        text = (code or node).get_text().rstrip("\n")
        return f"```{language}\n{text}\n```\n\n"
    if name == "hr":
        return "---\n\n"
    if name in ("ul", "ol"):
        return _list(node, depth) + ("\n" if depth == 0 else "")
    if name == "table":
        return _table(node)
    if name in ("img",):
        return _inline(node) + "\n\n"
    return "".join(_block(child, depth) for child in node.children)


def _list(node: Tag, depth: int) -> str:
    ordered = node.name == "ol"
    is_tasks = node.get("data-type") == "taskList"
    lines = []
    index = int(node.get("start", 1) or 1)
    for li in node.find_all("li", recursive=False):
        indent = "  " * depth
        if is_tasks or li.get("data-type") == "taskItem":
            marker = "- [x] " if li.get("data-checked") == "true" else "- [ ] "
        elif ordered:
            marker = f"{index}. "
            index += 1
        else:
            marker = "- "
        text_parts, nested = [], []
        for child in li.children:
            if isinstance(child, Tag) and child.name in ("ul", "ol"):
                nested.append(_list(child, depth + 1))
            elif isinstance(child, Tag) and child.name == "p":
                text_parts.append(_inline(child).strip())
            else:
                text_parts.append(_inline(child).strip())
        lines.append(f"{indent}{marker}{' '.join(part for part in text_parts if part)}")
        lines.extend(item.rstrip("\n") for item in nested if item)
    return "\n".join(lines) + "\n"


def _table(node: Tag) -> str:
    rows = []
    for tr in node.find_all("tr"):
        cells = [(_inline(cell).strip().replace("|", "\\|") or " ") for cell in tr.find_all(["th", "td"])]
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [" "] * (width - len(row)) for row in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join("---" for _ in range(width)) + " |"]
    out += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return "\n".join(out) + "\n\n"


def html_to_markdown(html: str, resolve_user: Optional[Callable[[str], Optional[str]]] = None) -> str:
    """resolve_user(plane_user_id) returns how a mention is written on GitHub ("@login" or a name)."""
    if not html or html.strip() in ("", EMPTY_HTML):
        return ""
    soup = BeautifulSoup(html, "lxml")
    body = soup.body or soup
    _MENTION_RESOLVER[0] = resolve_user
    try:
        markdown = "".join(_block(child) for child in body.children)
    finally:
        _MENTION_RESOLVER[0] = None
    return re.sub(r"\n{3,}", "\n\n", markdown).strip()
