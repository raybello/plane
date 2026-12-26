# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PQL tokenizer/parser: precedence, parentheses, every operator, and the error messages agents see."""

import pytest

from plane.integrations.compat.pql import BoolOp, Call, Comparison, Literal, PQLError, Predicate, parse, tokenize


def shape(node):
    """A compact, comparable rendering of the AST."""
    if isinstance(node, BoolOp):
        return (node.op, [shape(child) for child in node.children])
    if isinstance(node, Predicate):
        return ("call", node.name, [arg.value for arg in node.args])
    values = [
        (value.name, [a.value for a in value.args]) if isinstance(value, Call) else value.value for value in node.values
    ]
    return (node.field, node.op, values)


def error(text):
    with pytest.raises(PQLError) as caught:
        parse(text)
    return caught.value


class TestTokenizer:
    def test_kinds_and_positions(self):
        tokens = tokenize('priority>=  "a\\"b" (1, -2.5)')
        assert [(t.kind, t.value, t.pos) for t in tokens] == [
            ("IDENT", "priority", 1),
            ("OP", ">=", 9),
            ("STRING", 'a"b', 13),
            ("LPAREN", "(", 20),
            ("NUMBER", 1, 21),
            ("COMMA", ",", 22),
            ("NUMBER", -2.5, 24),
            ("RPAREN", ")", 28),
            ("EOF", None, 29),
        ]

    def test_single_quotes(self):
        assert tokenize("'x y'")[0].value == "x y"


class TestPrecedence:
    def test_not_binds_tighter_than_and_than_or(self):
        tree = parse('priority = "high" OR priority = "low" AND NOT isDraft = true')
        assert shape(tree) == (
            "OR",
            [
                ("priority", "=", ["high"]),
                ("AND", [("priority", "=", ["low"]), ("NOT", [("isDraft", "=", [True])])]),
            ],
        )

    def test_parentheses_override(self):
        tree = parse('(priority = "high" OR priority = "low") AND isOverdue()')
        assert shape(tree) == (
            "AND",
            [("OR", [("priority", "=", ["high"]), ("priority", "=", ["low"])]), ("call", "isOverdue", [])],
        )

    def test_nested_not_and_chains(self):
        tree = parse("NOT NOT isEpic() and hasChildren() AND isTopLevel()")
        assert shape(tree) == (
            "AND",
            [("NOT", [("NOT", [("call", "isEpic", [])])]), ("call", "hasChildren", []), ("call", "isTopLevel", [])],
        )

    def test_keywords_and_names_are_case_insensitive(self):
        assert shape(parse('PRIORITY in ("high") or ISEPIC()')) == (
            "OR",
            [("priority", "IN", ["high"]), ("call", "isEpic", [])],
        )


class TestOperators:
    @pytest.mark.parametrize("op", ["=", "!=", ">", ">=", "<", "<=", "~"])
    def test_comparison_operators(self, op):
        assert shape(parse(f'dueDate {op} "2025-01-01"')) == ("dueDate", op, ["2025-01-01"])

    def test_in_and_not_in(self):
        assert shape(parse('priority IN ("high", "urgent")')) == ("priority", "IN", ["high", "urgent"])
        assert shape(parse('stateGroup NOT IN ("completed","cancelled")')) == (
            "stateGroup",
            "NOT_IN",
            ["completed", "cancelled"],
        )

    def test_in_list_function(self):
        assert shape(parse("cycle IN activeCycle()")) == ("cycle", "IN", [("activeCycle", [])])
        assert shape(parse('assignee IN membersOf("project:x")')) == ("assignee", "IN", [("membersOf", ["project:x"])])

    @pytest.mark.parametrize(
        "text,op",
        [
            ("label IS NULL", "IS_NULL"),
            ("label IS EMPTY", "IS_NULL"),
            ("label IS NOT NULL", "IS_NOT_NULL"),
            ("label is not empty", "IS_NOT_NULL"),
        ],
    )
    def test_is_null_and_empty(self, text, op):
        assert shape(parse(text)) == ("label", op, [])

    def test_between(self):
        assert shape(parse("dueDate BETWEEN daysAgo(7) AND today() AND isOverdue()")) == (
            "AND",
            [("dueDate", "BETWEEN", [("daysAgo", [7]), ("today", [])]), ("call", "isOverdue", [])],
        )
        assert shape(parse('dueDate NOT BETWEEN "2025-01-01" AND "2025-02-01"'))[1] == "NOT_BETWEEN"

    def test_relation_and_bool_values(self):
        assert shape(parse('childOf("WEB-5")')) == ("call", "childOf", ["WEB-5"])
        node = parse("isArchived = false")
        assert isinstance(node, Comparison) and node.values[0] == Literal("bool", False, 14)


class TestErrors:
    @pytest.mark.parametrize(
        "text,message,position",
        [
            ("", "The query is empty", 1),
            ("priority =", "Expected a value after = for priority, found end of query", 11),
            ("priority = high", "quote strings", 12),
            ('(priority = "high"', "Expected ')' to close the '(' at position 1, found end of query", 19),
            ('priority = "high")', "Unmatched ')'", 18),
            ('priority = "high" priority = "low"', "Expected AND, OR or the end of the query, found 'priority'", 19),
            ('foo = "x"', "Unknown field 'foo'", 1),
            ('state__group = "started"', "filter with stateGroup", 1),
            ('priority "high"', "Expected an operator after priority", 10),
            ("label IS", "Expected NULL or EMPTY after IS, found end of query", 9),
            ('priority NOT "x"', "Expected IN or BETWEEN after NOT", 14),
            ('dueDate BETWEEN "a" "b"', "Expected AND between the two BETWEEN values", 21),
            ('priority IN ("a" "b")', "Expected ',' or ')' to close the IN list opened at position 13", 18),
            ("today()", "today() is a value, not a condition", 1),
            ("nope()", "Unknown function nope()", 1),
            ("wasEver(1)", "history query", 1),
            ("dueDate < isOverdue()", "isOverdue() is a condition on its own", 11),
            ('title ~ "unterminated', "Unterminated string", 9),
            ("title ~ “x”", "use straight quotes", 9),
            ('priority = "a" && isEpic()', "use AND / OR", 16),
            ("dueDate < today() - 7", "no arithmetic", 19),
            ("AND isEpic()", "Expected a condition", 1),
        ],
    )
    def test_messages_name_position_and_expectation(self, text, message, position):
        caught = error(text)
        assert message in caught.message
        assert caught.position == position
        assert caught.message.endswith(f"(at position {position})")
        assert caught.code == "syntax"

    def test_custom_properties_are_refused_as_unsupported(self):
        caught = error('cf["0b6c"] = "x"')
        assert caught.code == "unsupported" and "Custom properties" in caught.message and caught.position == 1

    def test_error_response_shape(self):
        response = error("priority =").response()
        assert response.status_code == 400
        assert set(response.data) == {"error", "pql", "code", "position"}
        assert response.data["pql"].startswith("Expected a value") and response.data["code"] == "pql_syntax"
        assert response.data["error"] == "Invalid PQL: " + response.data["pql"]
