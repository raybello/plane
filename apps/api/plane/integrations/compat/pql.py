# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PQL (Plane Query Language) for CE: the work item filter language the upstream MCP server teaches its agents.

`compile_pql(text, user=..., workspace=...)` tokenizes and parses the query (recursive descent, precedence
NOT > AND > OR, parentheses) and compiles it to a Django `Q` over `Issue`. Many-valued fields (assignee, label,
module, cycle, mention, subscriber) compile to `id IN (subquery on the through table)`, so no join multiplies
rows and soft-deleted links are ignored.

Work item set: like CE's list endpoints, a query covers `Issue.issue_objects` (no drafts, archived items, items
in triage or items of archived projects). A query that mentions `isDraft`, `isArchived` or `isIntake()` (as a
field or a predicate, anywhere) lifts that one exclusion, so `isDraft()` finds drafts and
`isArchived = false` is the default set.

Dates are evaluated in the requesting user's timezone (`User.user_timezone`, default UTC); weeks start on the
user's `Profile.start_of_the_week` (default Sunday). A day compared with a datetime field means the whole day.

Every problem raises `PQLError` (400) naming the position and what was expected; features CE has no data for
(milestone, teamspaceProject, membersOf("teamspace:…"), cf["…"]) raise `PQLError` with code `unsupported`.
"""

import calendar
import re
import uuid
import zoneinfo
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from django.db.models import CharField, Exists, OuterRef, Q, Value
from django.db.models.functions import Cast, Concat
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from plane.db.models import (
    Cycle,
    CycleIssue,
    Issue,
    IssueAssignee,
    IssueLabel,
    IssueMention,
    IssueRelation,
    IssueSubscriber,
    ModuleIssue,
    Profile,
    Project,
    ProjectMember,
    WorkspaceMember,
)

PRIORITIES = ("urgent", "high", "medium", "low", "none")
STATE_GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")
OPEN_GROUPS = ("backlog", "unstarted", "started")
STATE_GROUP_FUNCTIONS = {
    "openStates": OPEN_GROUPS,
    "closedStates": ("completed", "cancelled"),
    "activeStates": ("unstarted", "started"),
}
HISTORY_FUNCTIONS = (
    "wasEver",
    "was",
    "wasIn",
    "wasNot",
    "changed",
    "changedFrom",
    "changedTo",
    "changedAfter",
    "changedBefore",
    "updatedBy",
    "commentedBy",
    "fieldChangedBy",
    "wasAssignedTo",
)


class PQLError(Exception):
    """A query that can't be run. `position` is 1-based, counting characters of the query."""

    def __init__(self, message: str, position: Optional[int] = None, code: str = "invalid"):
        self.message = message if position is None else f"{message} (at position {position})"
        self.position = position
        self.code = code
        super().__init__(self.message)

    def response(self) -> Response:
        """The 400 the MCP server's PQL recovery path reads: it returns `body["pql"]` with the PQL reference."""
        body = {"error": f"Invalid PQL: {self.message}", "pql": self.message, "code": f"pql_{self.code}"}
        if self.position is not None:
            body["position"] = self.position
        return Response(body, status=status.HTTP_400_BAD_REQUEST)


def unsupported(what: str, position: Optional[int], detail: str = "") -> PQLError:
    return PQLError(
        f"{what} is not supported on this Plane edition (Community Edition){': ' + detail if detail else ''}",
        position,
        code="unsupported",
    )


# --------------------------------------------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------------------------------------------


@dataclass
class Token:
    kind: str  # STRING NUMBER IDENT OP LPAREN RPAREN COMMA LBRACK RBRACK EOF
    value: Any
    pos: int  # 1-based
    text: str = ""

    def describe(self) -> str:
        if self.kind == "EOF":
            return "end of query"
        if self.kind == "STRING":
            return f'string "{self.value}"'
        return f"'{self.text}'"


TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>-?\d+(?:\.\d+)?(?![A-Za-z_]))
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>!=|>=|<=|=|>|<|~)
  | (?P<punct>[(),\[\]])
  | (?P<quote>["'])
    """,
    re.VERBOSE,
)
PUNCT = {"(": "LPAREN", ")": "RPAREN", ",": "COMMA", "[": "LBRACK", "]": "RBRACK"}


def tokenize(text: str) -> List[Token]:
    tokens: List[Token] = []
    i = 0
    while i < len(text):
        match = TOKEN_RE.match(text, i)
        if not match:
            char = text[i]
            hint = ""
            if char in "“”‘’":
                hint = '; use straight quotes (") around strings'
            elif char in "&|":
                hint = "; use AND / OR"
            elif char in "+-*/":
                hint = "; PQL has no arithmetic, use a function such as daysAgo(7)"
            raise PQLError(f"Unexpected character '{char}'{hint}", i + 1, code="syntax")
        kind = match.lastgroup
        if kind == "quote":
            quote, start, j, chars = match.group(), i, i + 1, []
            while j < len(text) and text[j] != quote:
                if text[j] == "\\" and j + 1 < len(text):
                    j += 1
                chars.append(text[j])
                j += 1
            if j >= len(text):
                raise PQLError(f"Unterminated string: missing closing {quote}", start + 1, code="syntax")
            tokens.append(Token("STRING", "".join(chars), start + 1, text[start : j + 1]))
            i = j + 1
            continue
        raw = match.group()
        if kind == "number":
            tokens.append(Token("NUMBER", float(raw) if "." in raw else int(raw), i + 1, raw))
        elif kind == "ident":
            tokens.append(Token("IDENT", raw, i + 1, raw))
        elif kind == "op":
            tokens.append(Token("OP", raw, i + 1, raw))
        elif kind == "punct":
            tokens.append(Token(PUNCT[raw], raw, i + 1, raw))
        i = match.end()
    tokens.append(Token("EOF", None, len(text) + 1))
    return tokens


# --------------------------------------------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------------------------------------------


@dataclass
class Literal:
    kind: str  # string number bool
    value: Any
    pos: int


@dataclass
class Call:
    name: str  # canonical name
    args: List[Literal]
    pos: int


@dataclass
class Comparison:
    field: str  # canonical name
    op: str  # = != > >= < <= ~ IN NOT_IN IS_NULL IS_NOT_NULL BETWEEN NOT_BETWEEN
    values: List[Any]  # Literal | Call
    pos: int
    op_pos: int


@dataclass
class Predicate:
    name: str
    args: List[Literal]
    pos: int


@dataclass
class BoolOp:
    op: str  # AND OR NOT
    children: List[Any]


KEYWORDS = {"and", "or", "not", "in", "is", "null", "empty", "between", "true", "false"}

FIELD_NAMES = (
    "priority",
    "stateGroup",
    "isDraft",
    "isArchived",
    "title",
    "text",
    "id",
    "dueDate",
    "startDate",
    "createdAt",
    "updatedAt",
    "assignee",
    "state",
    "label",
    "cycle",
    "module",
    "project",
    "createdBy",
    "type",
    "milestone",
    "mention",
    "subscriber",
    "teamspaceProject",
)
DATE_FUNCTIONS = (
    "today",
    "now",
    "startOfDay",
    "endOfDay",
    "startOfWeek",
    "endOfWeek",
    "startOfMonth",
    "endOfMonth",
    "startOfYear",
    "endOfYear",
    "daysAgo",
    "daysFromNow",
    "weeksAgo",
    "weeksFromNow",
    "monthsAgo",
    "monthsFromNow",
)
USER_FUNCTIONS = ("currentUser", "membersOf", "workspaceMembers")
CYCLE_FUNCTIONS = ("activeCycle", "completedCycles", "upcomingCycles")
PREDICATES = (
    "isOverdue",
    "hasNoAssignee",
    "hasNoLabel",
    "isTopLevel",
    "isSubWorkItem",
    "isEpic",
    "hasChildren",
    "hasStartAndDueDates",
    "isDraft",
    "isArchived",
    "isIntake",
)
RELATION_FUNCTIONS = ("childOf", "parentOf", "linkedTo", "blockedBy", "blocks", "duplicateOf")
VALUE_FUNCTIONS = DATE_FUNCTIONS + USER_FUNCTIONS + CYCLE_FUNCTIONS + tuple(STATE_GROUP_FUNCTIONS)
STANDALONE_FUNCTIONS = PREDICATES + RELATION_FUNCTIONS
ALL_FUNCTIONS = VALUE_FUNCTIONS + STANDALONE_FUNCTIONS


def _canonical(names, name) -> Optional[str]:
    lowered = name.lower()
    return next((candidate for candidate in names if candidate.lower() == lowered), None)


class Parser:
    def __init__(self, text: str):
        self.tokens = tokenize(text)
        self.i = 0

    # -- helpers --
    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def peek(self, offset=1) -> Token:
        return self.tokens[min(self.i + offset, len(self.tokens) - 1)]

    def advance(self) -> Token:
        token = self.tokens[self.i]
        self.i += 1
        return token

    def is_kw(self, word, token=None) -> bool:
        token = token or self.tok
        return token.kind == "IDENT" and token.value.lower() == word

    def error(self, expected: str, token: Optional[Token] = None) -> PQLError:
        token = token or self.tok
        return PQLError(f"Expected {expected}, found {token.describe()}", token.pos, code="syntax")

    def expect(self, kind: str, expected: str) -> Token:
        if self.tok.kind != kind:
            raise self.error(expected)
        return self.advance()

    # -- grammar --
    def parse(self):
        if self.tok.kind == "EOF":
            raise PQLError("The query is empty", 1, code="syntax")
        node = self.parse_or()
        if self.tok.kind != "EOF":
            if self.tok.kind == "RPAREN":
                raise PQLError("Unmatched ')'", self.tok.pos, code="syntax")
            raise self.error("AND, OR or the end of the query")
        return node

    def parse_or(self):
        children = [self.parse_and()]
        while self.is_kw("or"):
            self.advance()
            children.append(self.parse_and())
        return children[0] if len(children) == 1 else BoolOp("OR", children)

    def parse_and(self):
        children = [self.parse_not()]
        while self.is_kw("and"):
            self.advance()
            children.append(self.parse_not())
        return children[0] if len(children) == 1 else BoolOp("AND", children)

    def parse_not(self):
        if self.is_kw("not"):
            self.advance()
            return BoolOp("NOT", [self.parse_not()])
        return self.parse_primary()

    def parse_primary(self):
        token = self.tok
        if token.kind == "LPAREN":
            self.advance()
            node = self.parse_or()
            if self.tok.kind != "RPAREN":
                raise self.error(f"')' to close the '(' at position {token.pos}")
            self.advance()
            return node
        if token.kind != "IDENT" or token.value.lower() in KEYWORDS:
            raise self.error("a condition: a field comparison (priority = \"high\"), a predicate (isOverdue()) or '('")
        if self.peek().kind == "LPAREN":
            return self.parse_standalone_call()
        return self.parse_comparison()

    def parse_standalone_call(self):
        token = self.advance()
        name = _canonical(ALL_FUNCTIONS, token.value)
        if name is None:
            history = _canonical(HISTORY_FUNCTIONS, token.value)
            if history:
                raise PQLError(
                    f"{history}() is a history query; PQL does not support history queries", token.pos, code="syntax"
                )
            raise PQLError(
                f"Unknown function {token.value}(); predicates are {', '.join(f + '()' for f in PREDICATES)} "
                f"and relation functions are {', '.join(f + '()' for f in RELATION_FUNCTIONS)}",
                token.pos,
                code="syntax",
            )
        if name not in STANDALONE_FUNCTIONS:
            raise PQLError(
                f"{name}() is a value, not a condition; compare a field to it (e.g. {_value_example(name)})",
                token.pos,
                code="syntax",
            )
        args = self.parse_args(name)
        return Predicate(name, args, token.pos)

    def parse_args(self, name) -> List[Literal]:
        self.expect("LPAREN", f"'(' after {name}")
        args: List[Literal] = []
        if self.tok.kind != "RPAREN":
            while True:
                token = self.tok
                if token.kind in ("STRING", "NUMBER"):
                    self.advance()
                    args.append(Literal("string" if token.kind == "STRING" else "number", token.value, token.pos))
                else:
                    raise self.error(f"a quoted string or a number as an argument of {name}()")
                if self.tok.kind == "COMMA":
                    self.advance()
                    continue
                break
        self.expect("RPAREN", f"')' to close {name}(")
        return args

    def parse_comparison(self):
        token = self.advance()
        if token.value.lower() == "cf" and self.tok.kind == "LBRACK":
            raise unsupported('Custom properties (cf["…"])', token.pos, "CE has no custom work item properties")
        name = _canonical(FIELD_NAMES, token.value)
        if name is None:
            if _canonical(ALL_FUNCTIONS, token.value):
                raise PQLError(f"{token.value} is a function; call it with parentheses", token.pos, code="syntax")
            hint = " (state__group is a count grouping key; filter with stateGroup)" if "__" in token.value else ""
            raise PQLError(
                f"Unknown field '{token.value}'{hint}; fields are {', '.join(FIELD_NAMES)}",
                token.pos,
                code="syntax",
            )
        op_token = self.tok
        if op_token.kind == "OP":
            self.advance()
            return Comparison(name, op_token.value, [self.parse_value(name, op_token.value)], token.pos, op_token.pos)
        if self.is_kw("in"):
            self.advance()
            return Comparison(name, "IN", self.parse_list(name), token.pos, op_token.pos)
        if self.is_kw("not"):
            self.advance()
            if self.is_kw("in"):
                self.advance()
                return Comparison(name, "NOT_IN", self.parse_list(name), token.pos, op_token.pos)
            if self.is_kw("between"):
                self.advance()
                return Comparison(name, "NOT_BETWEEN", self.parse_between(name), token.pos, op_token.pos)
            raise self.error("IN or BETWEEN after NOT")
        if self.is_kw("is"):
            self.advance()
            negated = False
            if self.is_kw("not"):
                self.advance()
                negated = True
            if not (self.is_kw("null") or self.is_kw("empty")):
                raise self.error("NULL or EMPTY after IS" + (" NOT" if negated else ""))
            self.advance()
            return Comparison(name, "IS_NOT_NULL" if negated else "IS_NULL", [], token.pos, op_token.pos)
        if self.is_kw("between"):
            self.advance()
            return Comparison(name, "BETWEEN", self.parse_between(name), token.pos, op_token.pos)
        raise self.error(f"an operator after {name} (=, !=, >, >=, <, <=, ~, IN, NOT IN, IS [NOT] NULL, BETWEEN)")

    def parse_between(self, name):
        low = self.parse_value(name, "BETWEEN")
        if not self.is_kw("and"):
            raise self.error("AND between the two BETWEEN values")
        self.advance()
        return [low, self.parse_value(name, "BETWEEN")]

    def parse_list(self, name) -> List[Any]:
        if self.tok.kind == "IDENT" and self.peek().kind == "LPAREN":
            return [self.parse_value(name, "IN")]
        open_token = self.expect("LPAREN", f"'(' to start the IN list for {name}, or a list function")
        values = [self.parse_value(name, "IN")]
        while self.tok.kind == "COMMA":
            self.advance()
            values.append(self.parse_value(name, "IN"))
        if self.tok.kind != "RPAREN":
            raise self.error(f"',' or ')' to close the IN list opened at position {open_token.pos}")
        self.advance()
        return values

    def parse_value(self, name, op):
        token = self.tok
        if token.kind == "STRING":
            self.advance()
            return Literal("string", token.value, token.pos)
        if token.kind == "NUMBER":
            self.advance()
            return Literal("number", token.value, token.pos)
        if token.kind == "IDENT":
            lowered = token.value.lower()
            if lowered in ("true", "false"):
                self.advance()
                return Literal("bool", lowered == "true", token.pos)
            if self.peek().kind == "LPAREN":
                self.advance()
                func = _canonical(ALL_FUNCTIONS, token.value)
                if func is None:
                    raise PQLError(
                        f"Unknown function {token.value}(); value functions are "
                        f"{', '.join(f + '()' for f in VALUE_FUNCTIONS)}",
                        token.pos,
                        code="syntax",
                    )
                if func in STANDALONE_FUNCTIONS:
                    example = f'{func}("WEB-5")' if func in RELATION_FUNCTIONS else f"{func}()"
                    raise PQLError(
                        f"{func}() is a condition on its own; use it without a comparison (e.g. {example})",
                        token.pos,
                        code="syntax",
                    )
                return Call(func, self.parse_args(func), token.pos)
            raise PQLError(
                f"Expected a value after {op} for {name}, found '{token.value}'; quote strings "
                f'(e.g. "{token.value}") or call a function with ()',
                token.pos,
                code="syntax",
            )
        raise self.error(f"a value after {op} for {name}")


def _value_example(name):
    if name in DATE_FUNCTIONS:
        return f"dueDate < {name}({'7' if name.endswith(('Ago', 'FromNow')) else ''})"
    if name in USER_FUNCTIONS:
        return f"assignee = {name}()" if name != "membersOf" else 'assignee IN membersOf("project:<uuid>")'
    if name in CYCLE_FUNCTIONS:
        return f"cycle IN {name}()"
    return f"stateGroup IN {name}()"


def parse(text: str):
    return Parser(text).parse()


# --------------------------------------------------------------------------------------------------------------
# Milestone hook: CE has no milestone model yet. When one lands, implement these two functions (filter and count
# grouping) and nothing else needs to change -- the parser already accepts `milestone` and the count endpoint
# already routes `milestone_id` here.
# --------------------------------------------------------------------------------------------------------------

MILESTONE_UNSUPPORTED = "milestones are not available yet (no milestone model)"


def milestone_q(op: str, milestone_ids: List[str], position: Optional[int]) -> Q:
    """Q for `milestone <op> <ids>` (op: = != IN NOT_IN IS_NULL IS_NOT_NULL). E.g. once Issue has a milestone FK:
    `Q(milestone_id__in=milestone_ids)` for =/IN, negated for !=/NOT_IN, `Q(milestone__isnull=True)` for IS_NULL."""
    raise unsupported("The milestone field", position, MILESTONE_UNSUPPORTED)


def milestone_group_pairs(issues) -> List[Tuple[Any, Any]]:
    """(issue id, milestone id) pairs for the count endpoint's `milestone_id` grouping, e.g.
    `list(issues.values_list("id", "milestone_id"))`."""
    raise unsupported("Grouping by milestone_id", None, MILESTONE_UNSUPPORTED)


# --------------------------------------------------------------------------------------------------------------
# Compiler
# --------------------------------------------------------------------------------------------------------------

# Many-valued fields: (through model, column holding the value, filter keeping only live linked rows)
SET_FIELDS = {
    "assignee": (IssueAssignee, "assignee_id", {}),
    "label": (IssueLabel, "label_id", {"label__deleted_at__isnull": True}),
    "module": (ModuleIssue, "module_id", {"module__deleted_at__isnull": True}),
    "cycle": (CycleIssue, "cycle_id", {"cycle__deleted_at__isnull": True}),
    "mention": (IssueMention, "mention_id", {}),
    "subscriber": (IssueSubscriber, "subscriber_id", {}),
}
FK_FIELDS = {"state": "state_id", "project": "project_id", "createdBy": "created_by_id", "type": "type_id"}
USER_FIELDS = {"assignee", "createdBy", "mention", "subscriber"}
DATE_FIELDS = {"dueDate": "target_date", "startDate": "start_date"}
DATETIME_FIELDS = {"createdAt": "created_at", "updatedAt": "updated_at"}
RESOLVER = {
    "assignee": "member list_workspace",
    "createdBy": "member list_workspace",
    "mention": "member list_workspace",
    "subscriber": "member list_workspace",
    "state": "state list",
    "label": "label list",
    "cycle": "cycle list",
    "module": "module list",
    "project": "project list",
    "type": "workitem_type list",
}
COMPARE = {">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}
EQUALITY_OPS = ("=", "!=", "IN", "NOT_IN")
NULL_OPS = ("IS_NULL", "IS_NOT_NULL")
OP_NAMES = {
    "NOT_IN": "NOT IN",
    "IS_NULL": "IS NULL/EMPTY",
    "IS_NOT_NULL": "IS NOT NULL/EMPTY",
    "NOT_BETWEEN": "NOT BETWEEN",
}


@dataclass
class Day:
    """A calendar day in the user's timezone."""

    value: date


@dataclass
class Instant:
    value: datetime


@dataclass
class CompiledPQL:
    q: Q
    lifted: Set[str] = field(default_factory=set)  # exclusions lifted: draft, archived, intake

    def work_items(self):
        """The work items the query runs over (see module docstring), filtered by it."""
        issues = Issue.objects.filter(project__archived_at__isnull=True, project__deleted_at__isnull=True)
        if "draft" not in self.lifted:
            issues = issues.filter(is_draft=False)
        if "archived" not in self.lifted:
            issues = issues.filter(archived_at__isnull=True)
        if "intake" not in self.lifted:
            issues = issues.exclude(state__group="triage")
        return issues.filter(self.q)


def default_work_items():
    """The set a query-less list covers; same rows as `Issue.issue_objects`."""
    return CompiledPQL(Q()).work_items()


def _add_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class Compiler:
    def __init__(self, user, workspace, now: Optional[datetime] = None):
        self.user = user
        self.workspace = workspace
        self.tz = zoneinfo.ZoneInfo(getattr(user, "user_timezone", None) or "UTC")
        self.now = now or timezone.now()
        self.today = self.now.astimezone(self.tz).date()
        self.lifted: Set[str] = set()
        self._week_start = None

    # -- entry --
    def compile(self, node) -> Q:
        if isinstance(node, BoolOp):
            parts = [self.compile(child) for child in node.children]
            if node.op == "NOT":
                return ~parts[0]
            result = parts[0]
            for part in parts[1:]:
                result = (result & part) if node.op == "AND" else (result | part)
            return result
        if isinstance(node, Predicate):
            return self.predicate(node)
        return self.comparison(node)

    # -- predicates --
    def predicate(self, node: Predicate) -> Q:
        name = node.name
        if name in RELATION_FUNCTIONS:
            if len(node.args) != 1 or node.args[0].kind != "string":
                raise PQLError(f'{name}() takes one work item id, e.g. {name}("WEB-5")', node.pos)
            return self.relation(name, node.args[0])
        if node.args:
            raise PQLError(f"{name}() takes no arguments", node.args[0].pos)
        if name == "isOverdue":
            return Q(target_date__lt=self.today, state__group__in=OPEN_GROUPS)
        if name == "hasNoAssignee":
            return ~self.in_set("assignee", None)
        if name == "hasNoLabel":
            return ~self.in_set("label", None)
        live_parent = Q(parent__isnull=False, parent__deleted_at__isnull=True)
        if name == "isTopLevel":
            return ~live_parent
        if name == "isSubWorkItem":
            return live_parent
        if name == "isEpic":
            return Q(type__is_epic=True) | Q(type__name__iexact="epic")
        if name == "hasChildren":
            return Q(Exists(Issue.issue_objects.filter(parent_id=OuterRef("id"))))
        if name == "hasStartAndDueDates":
            return Q(start_date__isnull=False, target_date__isnull=False)
        if name == "isDraft":
            self.lifted.add("draft")
            return Q(is_draft=True)
        if name == "isArchived":
            self.lifted.add("archived")
            return Q(archived_at__isnull=False)
        # isIntake: still in triage (CE's intake keeps pending/snoozed items in the project's triage state)
        self.lifted.add("intake")
        return Q(state__group="triage")

    def relation(self, name: str, arg: Literal) -> Q:
        target = self.resolve_work_item(arg)
        if name == "childOf":
            return Q(parent_id=target.id)
        if name == "parentOf":
            return Q(id=target.parent_id) if target.parent_id else Q(pk__in=[])
        rows = IssueRelation.objects.filter(workspace=self.workspace)
        if name == "blockedBy":  # items blocked by the target: rows (issue=item, related_issue=target, blocked_by)
            return Q(id__in=rows.filter(relation_type="blocked_by", related_issue_id=target.id).values("issue_id"))
        if name == "blocks":  # items that block the target: rows (issue=target, related_issue=item, blocked_by)
            return Q(id__in=rows.filter(relation_type="blocked_by", issue_id=target.id).values("related_issue_id"))
        relation_type = "relates_to" if name == "linkedTo" else "duplicate"
        rows = rows.filter(relation_type=relation_type)
        return Q(id__in=rows.filter(related_issue_id=target.id).values("issue_id")) | Q(
            id__in=rows.filter(issue_id=target.id).values("related_issue_id")
        )

    def resolve_work_item(self, arg: Literal) -> Issue:
        from plane.api.views.issue import visible_issue_q

        text = arg.value.strip()
        issues = Issue.objects.filter(workspace=self.workspace, project__deleted_at__isnull=True)
        try:
            lookup = Q(id=uuid.UUID(text))
        except ValueError:
            key, _, sequence = text.rpartition("-")
            if not key or not sequence.isdigit():
                raise PQLError(f'"{text}" is not a work item id: use PROJECT-N (e.g. "WEB-5") or a UUID', arg.pos)
            lookup = Q(project__identifier__iexact=key, sequence_id=int(sequence))
        visible = Issue.objects.filter(id=OuterRef("id")).filter(visible_issue_q(self.user))
        target = issues.filter(lookup).filter(Exists(visible)).first()
        if target is None:
            raise PQLError(f'Work item "{text}" was not found in this workspace', arg.pos)
        return target

    # -- comparisons --
    def comparison(self, node: Comparison) -> Q:
        name, op = node.field, node.op
        if name == "teamspaceProject":
            raise unsupported("The teamspaceProject field", node.pos, "CE has no teamspaces")
        if name == "milestone":
            self.check_op(node, EQUALITY_OPS + NULL_OPS)
            return milestone_q(op, self.uuids(node), node.pos)
        if name in ("priority", "stateGroup"):
            return self.enum(node)
        if name in ("isDraft", "isArchived"):
            return self.boolean(node)
        if name == "title":
            return self.title(node)
        if name == "text":
            self.check_op(node, ("~",))
            value = self.string(node.values[0], name)
            return Q(name__icontains=value) | Q(description_stripped__icontains=value)
        if name == "id":
            return self.identifier(node)
        if name in DATE_FIELDS or name in DATETIME_FIELDS:
            return self.temporal(node)
        if name in SET_FIELDS:
            return self.set_field(node)
        return self.fk_field(node)

    def check_op(self, node: Comparison, allowed):
        if node.op not in allowed:
            pretty = [OP_NAMES.get(op, op) for op in allowed]
            raise PQLError(
                f"Operator {OP_NAMES.get(node.op, node.op)} is not supported for {node.field}; use {', '.join(pretty)}",
                node.op_pos,
            )

    @staticmethod
    def negate(op: str, q: Q) -> Q:
        return ~q if op in ("!=", "NOT_IN", "NOT_BETWEEN", "IS_NOT_NULL") else q

    def string(self, value, name) -> str:
        if not isinstance(value, Literal) or value.kind != "string":
            raise PQLError(f"{name} expects a quoted string", value.pos)
        return value.value

    def enum(self, node: Comparison) -> Q:
        self.check_op(node, EQUALITY_OPS)
        name = node.field
        valid = PRIORITIES if name == "priority" else STATE_GROUPS
        values: List[str] = []
        for value in node.values:
            if isinstance(value, Call):
                if name != "stateGroup" or value.name not in STATE_GROUP_FUNCTIONS:
                    raise PQLError(f"{value.name}() can't be compared with {name}", value.pos)
                self.no_args(value)
                values.extend(STATE_GROUP_FUNCTIONS[value.name])
                continue
            text = self.string(value, name).strip().lower()
            if name == "stateGroup" and text == "triage":
                raise PQLError('stateGroup "triage" is not a filter value; use isIntake()', value.pos)
            if text not in valid:
                raise PQLError(f'"{value.value}" is not a valid {name}; use one of {", ".join(valid)}', value.pos)
            values.append(text)
        column = "priority" if name == "priority" else "state__group"
        return self.negate(node.op, Q(**{f"{column}__in": values}))

    def boolean(self, node: Comparison) -> Q:
        self.check_op(node, ("=", "!="))
        value = node.values[0]
        if isinstance(value, Literal) and value.kind == "string" and value.value.lower() in ("true", "false"):
            flag = value.value.lower() == "true"
        elif isinstance(value, Literal) and value.kind == "bool":
            flag = value.value
        else:
            raise PQLError(f"{node.field} expects true or false (unquoted)", value.pos)
        if node.op == "!=":
            flag = not flag
        if node.field == "isDraft":
            self.lifted.add("draft")
            return Q(is_draft=flag)
        self.lifted.add("archived")
        return Q(archived_at__isnull=not flag)

    def title(self, node: Comparison) -> Q:
        self.check_op(node, ("=", "!=", "~", "IN", "NOT_IN") + NULL_OPS)
        if node.op in NULL_OPS:
            return self.negate(node.op, Q(name=""))
        if node.op == "~":
            return Q(name__icontains=self.string(node.values[0], "title"))
        q = Q()
        for value in node.values:
            q |= Q(name__iexact=self.string(value, "title"))
        return self.negate(node.op, q)

    def identifier(self, node: Comparison) -> Q:
        self.check_op(node, ("=", "!=", "~", "IN", "NOT_IN"))
        if node.op == "~":
            prefix = self.string(node.values[0], "id").strip()
            keyed = Issue.objects.annotate(
                pql_key=Concat("project__identifier", Value("-"), Cast("sequence_id", CharField()))
            ).filter(workspace=self.workspace, pql_key__istartswith=prefix)
            return Q(id__in=keyed.values("id"))
        q = Q(pk__in=[])
        for value in node.values:
            text = self.string(value, "id").strip()
            try:
                q |= Q(id=uuid.UUID(text))
                continue
            except ValueError:
                pass
            key, _, sequence = text.rpartition("-")
            if not key or not sequence.isdigit():
                raise PQLError(f'"{text}" is not a work item id: use PROJECT-N (e.g. "WEB-11") or a UUID', value.pos)
            q |= Q(project__identifier__iexact=key, sequence_id=int(sequence))
        return self.negate(node.op, q)

    # -- dates --
    def week_start(self) -> int:
        if self._week_start is None:
            plane_day = Profile.objects.filter(user=self.user).values_list("start_of_the_week", flat=True).first()
            self._week_start = ((plane_day if plane_day is not None else 0) - 1) % 7  # Plane Sunday=0 -> Python 6
        return self._week_start

    def no_args(self, call: Call):
        if call.args:
            raise PQLError(f"{call.name}() takes no arguments", call.args[0].pos)

    def temporal_value(self, value, name):
        if isinstance(value, Literal):
            if value.kind != "string":
                raise PQLError(f'{name} expects a date "YYYY-MM-DD" or a date function such as today()', value.pos)
            text = value.value.strip()
            try:
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                    return Day(date.fromisoformat(text))
                moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                raise PQLError(f'"{text}" is not a valid date; use "YYYY-MM-DD"', value.pos)
            return Instant(moment if moment.tzinfo else moment.replace(tzinfo=self.tz))
        if value.name not in DATE_FUNCTIONS:
            raise PQLError(f"{value.name}() can't be compared with {name}; use a date function", value.pos)
        func, today = value.name, self.today
        if func.endswith(("Ago", "FromNow")):
            if len(value.args) != 1 or value.args[0].kind != "number" or not isinstance(value.args[0].value, int):
                raise PQLError(f"{func}() takes one whole number, e.g. {func}(7)", value.pos)
            n = value.args[0].value * (-1 if func.endswith("Ago") else 1)
            if func.startswith("days"):
                return Day(today + timedelta(days=n))
            if func.startswith("weeks"):
                return Day(today + timedelta(weeks=n))
            return Day(_add_months(today, n))
        self.no_args(value)
        if func == "now":
            return Instant(self.now)
        if func in ("today", "startOfDay", "endOfDay"):
            return Day(today)
        if func in ("startOfWeek", "endOfWeek"):
            start = today - timedelta(days=(today.weekday() - self.week_start()) % 7)
            return Day(start if func == "startOfWeek" else start + timedelta(days=6))
        if func == "startOfMonth":
            return Day(today.replace(day=1))
        if func == "endOfMonth":
            return Day(today.replace(day=calendar.monthrange(today.year, today.month)[1]))
        return Day(date(today.year, 1, 1) if func == "startOfYear" else date(today.year, 12, 31))

    def day_start(self, day: date) -> datetime:
        return datetime.combine(day, time.min, tzinfo=self.tz)

    def temporal(self, node: Comparison) -> Q:
        self.check_op(node, ("=", "!=", ">", ">=", "<", "<=", "BETWEEN", "NOT_BETWEEN") + NULL_OPS)
        name = node.field
        is_date = name in DATE_FIELDS
        column = DATE_FIELDS.get(name) or DATETIME_FIELDS[name]
        if node.op in NULL_OPS:
            return Q(**{f"{column}__isnull": node.op == "IS_NULL"})
        values = [self.temporal_value(value, name) for value in node.values]

        # Normalise each bound to [lower inclusive, upper exclusive) on the column's own type.
        def bounds(v):
            if is_date:
                day = v.value if isinstance(v, Day) else v.value.astimezone(self.tz).date()
                return day, day + timedelta(days=1), True
            if isinstance(v, Day):
                return self.day_start(v.value), self.day_start(v.value + timedelta(days=1)), True
            return v.value, v.value, False

        if node.op in ("BETWEEN", "NOT_BETWEEN"):
            low, _, _ = bounds(values[0])
            _, high, span = bounds(values[1])
            upper = Q(**{f"{column}__lt": high}) if span else Q(**{f"{column}__lte": high})
            return self.negate(node.op, Q(**{f"{column}__gte": low}) & upper)
        low, high, span = bounds(values[0])
        if not span:  # an instant against a datetime column
            if node.op in ("=", "!="):
                return self.negate(node.op, Q(**{column: low}))
            return Q(**{f"{column}__{COMPARE[node.op]}": low})
        within = Q(**{f"{column}__gte": low, f"{column}__lt": high})
        if node.op in ("=", "!="):
            return self.negate(node.op, within)
        if node.op == ">":
            return Q(**{f"{column}__gte": high})
        if node.op == ">=":
            return Q(**{f"{column}__gte": low})
        if node.op == "<":
            return Q(**{f"{column}__lt": low})
        return Q(**{f"{column}__lt": high})

    # -- ids --
    def uuids(self, node: Comparison) -> List[str]:
        name = node.field
        out: List[str] = []
        for value in node.values:
            if isinstance(value, Call):
                out.extend(self.id_function(value, name))
                continue
            if value.kind != "string":
                raise PQLError(f"{name} expects a quoted UUID", value.pos)
            try:
                out.append(str(uuid.UUID(value.value.strip())))
            except ValueError:
                lookup = f" -- look it up with `{RESOLVER[name]}`" if name in RESOLVER else ""
                raise PQLError(f'{name} expects a UUID, got "{value.value}"{lookup}', value.pos)
        return out

    def id_function(self, call: Call, name: str) -> List[str]:
        if call.name in USER_FUNCTIONS:
            if name not in USER_FIELDS:
                raise PQLError(f"{call.name}() returns users and can't be compared with {name}", call.pos)
            if call.name == "currentUser":
                self.no_args(call)
                return [str(self.user.id)]
            if call.name == "workspaceMembers":
                self.no_args(call)
                return [
                    str(member)
                    for member in WorkspaceMember.objects.filter(workspace=self.workspace, is_active=True).values_list(
                        "member_id", flat=True
                    )
                ]
            if len(call.args) != 1 or call.args[0].kind != "string":
                raise PQLError('membersOf() takes one argument, e.g. membersOf("project:<uuid>")', call.pos)
            arg = call.args[0]
            kind, _, ref = arg.value.partition(":")
            if kind == "teamspace":
                raise unsupported('membersOf("teamspace:…")', arg.pos, "CE has no teamspaces")
            if kind != "project":
                raise PQLError('membersOf() expects "project:<uuid>"', arg.pos)
            try:
                project_id = uuid.UUID(ref.strip())
            except ValueError:
                raise PQLError(f'membersOf() expects "project:<uuid>", got "{arg.value}"', arg.pos)
            if not Project.objects.filter(id=project_id, workspace=self.workspace).exists():
                raise PQLError(f"Project {project_id} was not found in this workspace", arg.pos)
            return [
                str(member)
                for member in ProjectMember.objects.filter(project_id=project_id, is_active=True).values_list(
                    "member_id", flat=True
                )
            ]
        if call.name in CYCLE_FUNCTIONS:
            if name != "cycle":
                raise PQLError(f"{call.name}() returns cycles and can't be compared with {name}", call.pos)
            self.no_args(call)
            cycles = Cycle.objects.filter(workspace=self.workspace)
            if call.name == "activeCycle":
                cycles = cycles.filter(start_date__lte=self.now, end_date__gte=self.now)
            elif call.name == "completedCycles":
                cycles = cycles.filter(end_date__lt=self.now)
            else:
                cycles = cycles.filter(start_date__gt=self.now)
            return [str(cycle) for cycle in cycles.values_list("id", flat=True)]
        raise PQLError(f"{call.name}() can't be compared with {name}", call.pos)

    def in_set(self, name: str, ids: Optional[List[str]]) -> Q:
        model, column, live = SET_FIELDS[name]
        rows = model.objects.filter(**live)
        if ids is not None:
            rows = rows.filter(**{f"{column}__in": ids})
        return Q(id__in=rows.values("issue_id"))

    def set_field(self, node: Comparison) -> Q:
        self.check_op(node, EQUALITY_OPS + NULL_OPS)
        if node.op == "IS_NULL":
            return ~self.in_set(node.field, None)
        if node.op == "IS_NOT_NULL":
            return self.in_set(node.field, None)
        return self.negate(node.op, self.in_set(node.field, self.uuids(node)))

    def fk_field(self, node: Comparison) -> Q:
        self.check_op(node, EQUALITY_OPS + NULL_OPS)
        column = FK_FIELDS[node.field]
        if node.op in NULL_OPS:
            return Q(**{f"{column}__isnull": node.op == "IS_NULL"})
        return self.negate(node.op, Q(**{f"{column}__in": self.uuids(node)}))


def compile_pql(text: str, *, user, workspace, now: Optional[datetime] = None) -> CompiledPQL:
    """Parse and compile `text`; raises PQLError."""
    compiler = Compiler(user, workspace, now=now)
    q = compiler.compile(parse(text))
    return CompiledPQL(q, compiler.lifted)


# --------------------------------------------------------------------------------------------------------------
# Count grouping
# --------------------------------------------------------------------------------------------------------------

GROUP_BY_VALUES = (
    "state_id",
    "state__group",
    "priority",
    "project_id",
    "type_id",
    "labels__id",
    "assignees__id",
    "issue_module__module_id",
    "release_work_items__release_id",
    "cycle_id",
    "milestone_id",
    "created_by",
    "target_date",
    "start_date",
)
SCALAR_GROUPS = {
    "state_id": "state_id",
    "state__group": "state__group",
    "priority": "priority",
    "project_id": "project_id",
    "type_id": "type_id",
    "created_by": "created_by_id",
    "target_date": "target_date",
    "start_date": "start_date",
}
SET_GROUPS = {
    "labels__id": "label",
    "assignees__id": "assignee",
    "issue_module__module_id": "module",
    "cycle_id": "cycle",
}


def group_pairs(issues, key: str) -> List[Tuple[Any, Any]]:
    """(issue id, group value) for every value an issue has in the dimension (none -> no pair)."""
    if key in SCALAR_GROUPS:
        return list(issues.values_list("id", SCALAR_GROUPS[key]))
    if key in SET_GROUPS:
        model, column, live = SET_FIELDS[SET_GROUPS[key]]
        return list(model.objects.filter(issue_id__in=issues.values("id"), **live).values_list("issue_id", column))
    if key == "milestone_id":
        return milestone_group_pairs(issues)
    raise unsupported(f"Grouping by {key}", None, "CE has no releases")


def _group_key(value) -> str:
    if value is None:
        return "None"
    return value.isoformat() if isinstance(value, date) else str(value)


def grouped_counts(issues, group_by: Optional[str], sub_group_by: Optional[str]) -> Dict[str, Any]:
    """The SDK's WorkItemGroupedCountResponse for `issues`; "None" collects items with no value."""
    ids = list(issues.values_list("id", flat=True).distinct())
    body: Dict[str, Any] = {
        "grouped_by": group_by or None,
        "sub_grouped_by": sub_group_by or None,
        "total_count": len(ids),
        "grouped_counts": {},
    }
    if not group_by:
        return body

    def keys_by_issue(key):
        found: Dict[Any, List[str]] = {}
        for issue_id, value in group_pairs(issues, key):
            keys = found.setdefault(issue_id, [])
            label = _group_key(value)
            if label not in keys:
                keys.append(label)
        return found

    groups = keys_by_issue(group_by)
    sub_groups = keys_by_issue(sub_group_by) if sub_group_by else None
    counts: Dict[str, Any] = body["grouped_counts"]
    for issue_id in ids:
        for key in groups.get(issue_id) or ["None"]:
            entry = counts.setdefault(
                key, {"count": 0, **({"sub_grouped_counts": {}} if sub_groups is not None else {})}
            )
            entry["count"] += 1
            if sub_groups is not None:
                for sub_key in sub_groups.get(issue_id) or ["None"]:
                    sub = entry["sub_grouped_counts"].setdefault(sub_key, {"count": 0})
                    sub["count"] += 1
    return body
