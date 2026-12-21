"""Restricted boolean filter expressions -> Polars expressions (ADR 0005).

Grammar (a strict subset of Python expressions):

    expr  := expr 'and' expr | expr 'or' expr | 'not' expr | '(' expr ')' | cmp | column
    cmp   := operand OP operand      OP in == != < <= > >=
           | column 'in' '[' literal, ... ']' | column 'not in' '[' ... ']'
    operand := column | literal (string, number, True/False)

A bare column must be boolean (``secured_flag``). Anything else (calls, attributes,
arithmetic, subscripts) is rejected, so a config file can never execute code.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from typing import Any

import polars as pl

from ecl.errors import ConfigError

_CMP: dict[type[ast.cmpop], Callable[[pl.Expr, Any], pl.Expr]] = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}


class _Translator:
    def __init__(self, text: str, columns: frozenset[str]) -> None:
        self.text = text
        self.columns = columns

    def fail(self, node: ast.AST, why: str) -> ConfigError:
        col = getattr(node, "col_offset", 0)
        return ConfigError(f"Segment filter {self.text!r}: {why} (at character {col + 1})")

    def column(self, node: ast.Name) -> pl.Expr:
        if node.id in {"True", "False"}:
            raise self.fail(node, "use a column name here")
        if node.id not in self.columns:
            raise self.fail(node, f"unknown column '{node.id}'")
        return pl.col(node.id)

    def literal(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant) and isinstance(node.value, str | int | float | bool):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            v = self.literal(node.operand)
            if isinstance(v, int | float) and not isinstance(v, bool):
                return -v
        raise self.fail(node, "expected a string, number or True/False literal")

    def operand(self, node: ast.AST) -> pl.Expr | Any:
        return self.column(node) if isinstance(node, ast.Name) else self.literal(node)

    def expr(self, node: ast.AST) -> pl.Expr:
        if isinstance(node, ast.BoolOp):
            parts = [self.expr(v) for v in node.values]
            out = parts[0]
            for p in parts[1:]:
                out = (out & p) if isinstance(node.op, ast.And) else (out | p)
            return out
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return ~self.expr(node.operand)
        if isinstance(node, ast.Name):
            return self.column(node)
        if isinstance(node, ast.Compare):
            return self.compare(node)
        raise self.fail(node, f"'{type(node).__name__}' is not allowed")

    def compare(self, node: ast.Compare) -> pl.Expr:
        if len(node.ops) != 1:
            raise self.fail(node, "chained comparisons are not allowed; use 'and'")
        op, right = node.ops[0], node.comparators[0]
        if isinstance(op, ast.In | ast.NotIn):
            if not isinstance(node.left, ast.Name) or not isinstance(right, ast.List | ast.Tuple):
                raise self.fail(node, "'in' needs a column on the left and a [list] on the right")
            values = [self.literal(e) for e in right.elts]
            e = self.column(node.left).is_in(values)
            return ~e if isinstance(op, ast.NotIn) else e
        fn = _CMP.get(type(op))
        if fn is None:
            raise self.fail(node, f"operator '{type(op).__name__}' is not allowed")
        left = self.operand(node.left)
        rhs = self.operand(right)
        if not isinstance(left, pl.Expr):
            if not isinstance(rhs, pl.Expr):
                raise self.fail(node, "a comparison needs at least one column")
            left, rhs = rhs, left
            fn = _CMP[_MIRROR.get(type(op), type(op))]
        return fn(left, rhs)


_MIRROR: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Lt: ast.Gt,
    ast.Gt: ast.Lt,
    ast.LtE: ast.GtE,
    ast.GtE: ast.LtE,
}


def parse_filter(text: str, columns: frozenset[str]) -> pl.Expr:
    """Translate ``text`` into a Polars boolean expression over ``columns``."""
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise ConfigError(f"Segment filter {text!r} is not a valid expression: {exc.msg}") from exc
    return _Translator(text, columns).expr(tree.body)
