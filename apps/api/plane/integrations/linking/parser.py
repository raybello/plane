# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Find work item references in branch names, PR titles, descriptions and commit messages.

Two modes, chosen per workspace:

linear (default)
    - An ID in the branch name or title links it as `closes`.
    - In the description (or a commit message), an ID needs a magic word:
        closing   close(s|d|ing) fix(es|ed|ing) resolve(s|d|ing) complete(s|d|ing) implement(s|ed|ing)
                  -> closes
        progress  ref refs references "part of" "contributes to" toward(s)  -> contributes
        relation  "relates to" "related to"                                 -> relates
    - Several IDs can follow one magic word: "Fixes ENG-1, ENG-2 and WEB-3".
    - `skip ENG-1` / `ignore ENG-1` removes the link wherever else the ID appears.
plane
    - `[ENG-1]` in the title or description links as `closes` (state automation).
    - A bare `ENG-1` in the title, description or branch links as `relates` (reference only).
    - skip / ignore work as above.

Trailers (both modes, descriptions and commit messages; see trailers.py)
    - `Plane: closes ENG-1` takes the type from the magic word; `Plane: ENG-1` is a reference
      (contributes). `Plane-Refs: ENG-1, ENG-2` are references. `Plane: skip ENG-1` skips.

Work item URLs (`.../browse/ENG-1/`) count wherever an ID would. `ENG-NEW`
tokens are reported separately so a later step can create the work item.
Only identifiers of real projects (passed in) are matched, so "UTF-8" or
"ISO-9001" never link unless such a project exists.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from plane.integrations.linking.trailers import parse_trailers

CLOSES = "closes"
CONTRIBUTES = "contributes"
RELATES = "relates"

STRENGTH = {RELATES: 1, CONTRIBUTES: 2, CLOSES: 3}

MODE_LINEAR = "linear"
MODE_PLANE = "plane"

_CLOSING = (
    r"(?:close[sd]?|closing|fix(?:e[sd])?|fixing|resolve[sd]?|resolving"
    r"|complete[sd]?|completing|implement(?:s|ed|ing)?)"
)
_PROGRESS = r"(?:refs?|references|part\s+of|contributes\s+to|towards?)"
_RELATION = r"(?:relate[sd]\s+to)"
_SKIP = r"(?:skip|ignore)"

# A reference: KEY-123, or a work item URL ending in KEY-123. The key is case-insensitive.
_ID = r"[A-Za-z][A-Za-z0-9]{0,11}-(?:\d+|NEW)"
_URL_ID = rf"https?://[^\s<>()\[\]]+?/browse/(?P<urlid>{_ID})/?"
_REF = rf"(?:{_URL_ID}|(?<![A-Za-z0-9_/-])(?P<id>{_ID})(?![A-Za-z0-9_-]))"
_REF_NOGROUP = rf"(?:https?://[^\s<>()\[\]]+?/browse/{_ID}/?|(?<![A-Za-z0-9_/-]){_ID}(?![A-Za-z0-9_-]))"
# The list after a magic word: refs separated by commas, "and", "&" or whitespace.
_REF_LIST = rf"{_REF_NOGROUP}(?:\s*(?:,|&|\band\b)?\s*{_REF_NOGROUP})*"

_MAGIC_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<word>{_CLOSING}|{_PROGRESS}|{_RELATION}|{_SKIP})\s*:?\s+(?P<refs>{_REF_LIST})",
    re.IGNORECASE,
)
_REF_RE = re.compile(_REF, re.IGNORECASE)
_BRACKET_RE = re.compile(rf"\[\s*(?P<id>{_ID})\s*\]", re.IGNORECASE)
_BRANCH_RE = re.compile(rf"(?<![A-Za-z0-9])(?P<id>{_ID})(?![0-9])", re.IGNORECASE)


@dataclass(frozen=True)
class Reference:
    identifier: str  # project identifier, upper case
    sequence: int
    link_type: str
    source: str  # branch | title | body | commit

    @property
    def key(self) -> str:
        return f"{self.identifier}-{self.sequence}"


@dataclass
class ParseResult:
    references: List[Reference] = field(default_factory=list)
    skipped: Set[str] = field(default_factory=set)  # "KEY-1"
    new_items: List[Tuple[str, str]] = field(default_factory=list)  # (project identifier, link_type)

    def by_key(self) -> Dict[str, Reference]:
        """Strongest reference per work item, skipped ones removed."""
        best: Dict[str, Reference] = {}
        for ref in self.references:
            if ref.key in self.skipped:
                continue
            current = best.get(ref.key)
            if current is None or STRENGTH[ref.link_type] > STRENGTH[current.link_type]:
                best[ref.key] = ref
        return best


def _word_type(word: str) -> Optional[str]:
    word = re.sub(r"\s+", " ", word.lower())
    if re.fullmatch(_SKIP, word):
        return "skip"
    if re.fullmatch(_RELATION, word):
        return RELATES
    if re.fullmatch(_PROGRESS, word):
        return CONTRIBUTES
    if re.fullmatch(_CLOSING, word):
        return CLOSES
    return None


def _split(token: str) -> Tuple[str, str]:
    key, _, number = token.rpartition("-")
    return key.upper(), number.upper()


class ReferenceParser:
    def __init__(self, identifiers: Iterable[str], mode: str = MODE_LINEAR):
        self.identifiers = {identifier.upper() for identifier in identifiers}
        self.mode = mode if mode in (MODE_LINEAR, MODE_PLANE) else MODE_LINEAR

    # --- building blocks ---------------------------------------------------
    def _accept(self, token: str, link_type: str, source: str, result: ParseResult) -> None:
        key, number = _split(token)
        if key not in self.identifiers:
            return
        if number == "NEW":
            if (key, link_type) not in result.new_items:
                result.new_items.append((key, link_type))
            return
        result.references.append(Reference(key, int(number), link_type, source))

    def _refs_in(self, text: str) -> List[str]:
        return [match.group("urlid") or match.group("id") for match in _REF_RE.finditer(text)]

    def _magic(self, text: str, source: str, result: ParseResult, *, allow_link_words: bool = True) -> None:
        for match in _MAGIC_RE.finditer(text):
            kind = _word_type(match.group("word"))
            for token in self._refs_in(match.group("refs")):
                if kind == "skip":
                    key, number = _split(token)
                    if key in self.identifiers and number != "NEW":
                        result.skipped.add(f"{key}-{int(number)}")
                elif allow_link_words and kind:
                    self._accept(token, kind, source, result)

    def _trailers(self, text: str, source: str, result: ParseResult) -> None:
        """`Plane:` and `Plane-Refs:` trailers link in both modes; a bare ID is a reference."""
        trailers = parse_trailers(text)
        for value in trailers.get("plane", []):
            typed: Set[str] = set()
            for match in _MAGIC_RE.finditer(value):
                kind = _word_type(match.group("word"))
                for token in self._refs_in(match.group("refs")):
                    typed.add(token.upper())
                    if kind == "skip":
                        key, number = _split(token)
                        if key in self.identifiers and number != "NEW":
                            result.skipped.add(f"{key}-{int(number)}")
                    elif kind:
                        self._accept(token, kind, source, result)
            for token in self._refs_in(value):
                if token.upper() not in typed:
                    self._accept(token, CONTRIBUTES, source, result)
        for value in trailers.get("plane-refs", []):
            for token in self._refs_in(value):
                self._accept(token, CONTRIBUTES, source, result)

    # --- entry points ------------------------------------------------------
    def parse_branch(self, branch: str, result: ParseResult) -> None:
        link_type = CLOSES if self.mode == MODE_LINEAR else RELATES
        for match in _BRANCH_RE.finditer(branch or ""):
            if not match.group("id").upper().endswith("-NEW"):
                self._accept(match.group("id"), link_type, "branch", result)

    def parse_title(self, title: str, result: ParseResult) -> None:
        title = title or ""
        if self.mode == MODE_PLANE:
            bracketed = {m.group("id").upper() for m in _BRACKET_RE.finditer(title)}
            for token in bracketed:
                self._accept(token, CLOSES, "title", result)
            for token in self._refs_in(title):
                if token.upper() not in bracketed:
                    self._accept(token, RELATES, "title", result)
            self._magic(title, "title", result, allow_link_words=False)
            return
        # Linear: a magic word in the title sets the type; any other ID in the title closes.
        before = len(result.references)
        before_new = len(result.new_items)
        self._magic(title, "title", result)
        typed = {ref.key for ref in result.references[before:]}
        typed_new = {key for key, _ in result.new_items[before_new:]}
        for token in self._refs_in(title):
            key, number = _split(token)
            if number == "NEW":
                if key not in typed_new:
                    self._accept(token, CLOSES, "title", result)
                continue
            if f"{key}-{int(number)}" in typed:
                continue
            self._accept(token, CLOSES, "title", result)

    def parse_body(self, body: str, result: ParseResult, source: str = "body") -> None:
        self._trailers(body or "", source, result)
        body = _strip_quotes_and_code(body or "")
        if self.mode == MODE_PLANE:
            bracketed = {m.group("id").upper() for m in _BRACKET_RE.finditer(body)}
            for token in bracketed:
                self._accept(token, CLOSES, source, result)
            for token in self._refs_in(body):
                if token.upper() not in bracketed:
                    self._accept(token, RELATES, source, result)
            self._magic(body, source, result, allow_link_words=False)
            return
        before_new = len(result.new_items)
        self._magic(body, source, result)
        typed_new = {key for key, _ in result.new_items[before_new:]}
        for token in self._refs_in(body):
            key, number = _split(token)
            if number == "NEW" and key not in typed_new:
                self._accept(token, CONTRIBUTES, source, result)

    def parse_pull_request(self, *, branch: str = "", title: str = "", body: str = "") -> ParseResult:
        result = ParseResult()
        self.parse_branch(branch, result)
        self.parse_title(title, result)
        self.parse_body(body, result)
        return result

    def parse_commit(self, message: str) -> ParseResult:
        """Commit messages always need a magic word (both modes), like Linear's commit linking."""
        result = ParseResult()
        self._magic(_strip_quotes_and_code(message or ""), "commit", result)
        self._trailers(message or "", "commit", result)
        return result


_CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_QUOTE_RE = re.compile(r"^\s*>.*$", re.MULTILINE)
_LINKBACK_RE = re.compile(r"<!--\s*plane-linkback\s*-->.*?<!--\s*/plane-linkback\s*-->", re.DOTALL)


def _strip_quotes_and_code(text: str) -> str:
    """Ignore code, quoted replies and our own linkback block so examples don't create links."""
    text = _LINKBACK_RE.sub(" ", text)
    text = _CODE_RE.sub(" ", text)
    return _QUOTE_RE.sub(" ", text)
