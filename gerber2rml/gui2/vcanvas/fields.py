"""Number fields that take simple sums, as a drawing program's do.

``40/2`` is 20; ``+5`` adds 5 to what the field holds, ``-5`` takes 5 off
(type ``0-5`` for minus five), ``*2`` doubles it, ``/2`` halves it. Units
typed after a number (``mm``) are ignored. Anything else is refused, and the
field keeps its value.
"""
from __future__ import annotations

import ast
import operator
import re

from PySide6.QtGui import QValidator
from PySide6.QtWidgets import QDoubleSpinBox

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}


def _ev(node):
    if isinstance(node, ast.Expression):
        return _ev(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_ev(node.left), _ev(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_ev(node.operand))
    raise ValueError("not a sum")


def eval_expr(text: str, current: float | None = None) -> float | None:
    """The value of ``text``, or None when it is not a sum. A leading
    + - * / works on ``current``."""
    t = text.strip().replace(",", ".")
    t = re.sub(r"\s*(mm|deg|°|%)", "", t)
    t = t.replace("×", "*").replace("x", "*").strip()
    if not t:
        return None
    if current is not None and t[0] in "+-*/" and len(t) > 1:
        t = f"({current!r}){t}"
    try:
        v = _ev(ast.parse(t, mode="eval"))
    except (SyntaxError, ValueError, ZeroDivisionError, TypeError):
        return None
    return v if v == v and abs(v) != float("inf") else None


class ExprSpin(QDoubleSpinBox):
    """A QDoubleSpinBox that takes ``eval_expr`` sums."""

    def validate(self, text, pos):
        core = text
        if self.suffix() and core.endswith(self.suffix()):
            core = core[: -len(self.suffix())]
        if eval_expr(core, self.value()) is not None:
            return QValidator.Acceptable, text, pos
        return QValidator.Intermediate, text, pos

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._memo = ("", 0.0)
        self.editingFinished.connect(self._forget)

    def _forget(self):
        self._memo = ("", 0.0)

    def valueFromText(self, text):
        # Qt reads the text more than once: "+5" must add 5 once, not each time
        if text == self._memo[0]:
            return self._memo[1]
        core = text
        if self.suffix() and core.endswith(self.suffix()):
            core = core[: -len(self.suffix())]
        v = eval_expr(core, self.value())
        v = self.value() if v is None else v
        self._memo = (text, v)
        return v

    def fixup(self, text):
        return self.textFromValue(self.value())
