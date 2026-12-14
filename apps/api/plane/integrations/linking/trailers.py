# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Git-style trailers in PR descriptions and commit messages.

    Plane: closes MCORE-61
    Plane-Refs: MCORE-12, MCORE-13
    Plane-Agent: claude
    Co-authored-by: Claude <noreply@example.test>

The Plane trailers (and Co-authored-by) count on any line of the text, so an agent
can put them anywhere in a PR description. Other `Key: value` lines count only in
the final paragraph when every line of it is a trailer, which is git's rule. Lines in
code blocks and quoted replies never count.
"""

import re
from typing import Dict, List

KNOWN_TRAILERS = ("plane", "plane-refs", "plane-agent", "co-authored-by")

_TRAILER_RE = re.compile(r"^(?P<key>[A-Za-z][A-Za-z0-9-]{0,62})[ \t]*:[ \t]*(?P<value>\S.*?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_LINKBACK_RE = re.compile(r"<!--\s*plane-linkback\s*-->.*?<!--\s*/plane-linkback\s*-->", re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _visible_lines(text: str) -> List[str]:
    """Lines outside code fences, quotes and HTML comments; hidden lines become blank."""
    text = _LINKBACK_RE.sub(" ", text or "")
    text = _COMMENT_RE.sub(" ", text)
    lines: List[str] = []
    in_fence = False
    for line in text.replace("\r\n", "\n").split("\n"):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            lines.append("")
            continue
        if in_fence or line.lstrip().startswith(">"):
            lines.append("")
            continue
        lines.append(line)
    return lines


def _final_block(lines: List[str]) -> set:
    """Indexes of the last paragraph when it consists only of trailer lines."""
    end = len(lines)
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    start = end
    while start > 0 and lines[start - 1].strip():
        start -= 1
    block = range(start, end)
    if block and all(_TRAILER_RE.match(lines[index].strip()) for index in block):
        return set(block)
    return set()


def parse_trailers(text: str) -> Dict[str, List[str]]:
    """Trailers in `text`: lower-cased trailer name -> raw values, in the order they appear."""
    lines = _visible_lines(text)
    final = _final_block(lines)
    trailers: Dict[str, List[str]] = {}
    for index, line in enumerate(lines):
        match = _TRAILER_RE.match(line.strip())
        if not match:
            continue
        key = match.group("key").lower()
        if key in KNOWN_TRAILERS or index in final:
            trailers.setdefault(key, []).append(match.group("value"))
    return trailers
