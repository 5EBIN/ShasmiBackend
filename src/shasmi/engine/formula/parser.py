"""Tokenizer and shunting-yard parser for worksheet formulas.

Grammar: decimal numbers (no exponent notation), names (case-insensitive, letters, digits, `_`),
`+ - * / ^`, postfix `%` (divide by 100), parentheses, and calls to a fixed list of functions.
`^` binds tighter than unary minus, so `-2^2` is -4 (the usual maths convention; Excel gives 4).

Caps (stack audit A11, backend audit BK13): length and token count are checked in the tokenizer
before parsing; nesting depth is an explicit counter; the parser and evaluator are iterative, with
no Python recursion and no `ast`/`eval`. Output is a reverse-Polish program.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from typing import Final

from shasmi.core.money import D
from shasmi.engine.errors import CalcCode, CalcError

__all__ = ["FUNCTIONS", "LIMITS", "Formula", "Op", "Step", "compile_formula"]


@dataclass(frozen=True, slots=True)
class Limits:
    """Parser caps."""

    max_length: int = 2000
    max_tokens: int = 500
    max_depth: int = 32
    max_exponent: int = 10
    max_magnitude: int = 30  # results must stay below 10**30


LIMITS: Final = Limits()

# name -> (min args, max args)
FUNCTIONS: Final[dict[str, tuple[int, int]]] = {
    "MIN": (1, 50),
    "MAX": (1, 50),
    "ABS": (1, 1),
    "CEIL": (1, 1),
    "FLOOR": (1, 1),
    "ROUND": (1, 2),
}


class Op(Enum):
    """Reverse-Polish instruction kinds."""

    NUM = 1
    VAR = 2
    ADD = 3
    SUB = 4
    MUL = 5
    DIV = 6
    POW = 7
    NEG = 8
    PCT = 9
    CALL = 10


@dataclass(frozen=True, slots=True)
class Step:
    """One instruction: `value` is a Decimal for NUM, a name for VAR and CALL; `argc` for CALL."""

    op: Op
    pos: int
    value: Decimal | str | None = None
    argc: int = 0


@dataclass(frozen=True, slots=True)
class Formula:
    """A parsed formula: the source, its program and the names it reads."""

    source: str
    program: tuple[Step, ...]
    names: frozenset[str]
    constant: Decimal | None = None  # set when the program is one number

    @staticmethod
    def build(source: str, program: tuple[Step, ...], names: frozenset[str]) -> Formula:
        """Make a Formula, recording its value when the program is a single number."""
        value = program[0].value if len(program) == 1 and program[0].op is Op.NUM else None
        return Formula(source, program, names, value if isinstance(value, Decimal) else None)


_BINARY: Final = {"+": (Op.ADD, 1), "-": (Op.SUB, 1), "*": (Op.MUL, 2), "/": (Op.DIV, 2), "^": (Op.POW, 4)}
_NEG_PREC: Final = 3
_SINGLE: Final = set("+-*/^%(),")


@dataclass(frozen=True, slots=True)
class _Tok:
    kind: str  # "num", "name", or the punctuation character itself
    text: str
    pos: int


def _syntax(msg: str, pos: int) -> CalcError:
    return CalcError(CalcCode.FORMULA_SYNTAX, msg, position=pos)


def _scan_number(source: str, i: int) -> int:
    n = len(source)
    while i < n and source[i].isascii() and source[i].isdigit():
        i += 1
    if i < n and source[i] == ".":
        i += 1
        while i < n and source[i].isascii() and source[i].isdigit():
            i += 1
    return i


def _scan_name(source: str, i: int) -> int:
    n = len(source)
    while i < n and source[i].isascii() and (source[i].isalnum() or source[i] == "_"):
        i += 1
    return i


def _tokenize(source: str) -> list[_Tok]:
    if len(source) > LIMITS.max_length:
        raise CalcError(CalcCode.FORMULA_LIMIT, f"formula longer than {LIMITS.max_length} characters")
    toks: list[_Tok] = []
    i = 0
    while i < len(source):
        ch = source[i]
        if ch in " \t":
            i += 1
            continue
        start = i
        if ch.isascii() and (ch.isdigit() or ch == "."):
            i = _scan_number(source, i)
            text = source[start:i]
            if text == "." or (i < len(source) and source[i] == "."):
                raise _syntax("malformed number", start)
            toks.append(_Tok("num", text, start))
        elif ch.isascii() and (ch.isalpha() or ch == "_"):
            i = _scan_name(source, i)
            toks.append(_Tok("name", source[start:i].upper(), start))
        elif ch in _SINGLE:
            i += 1
            toks.append(_Tok(ch, ch, start))
        else:
            raise _syntax(f"unexpected character {ch!r}", start)
        if len(toks) > LIMITS.max_tokens:
            raise CalcError(CalcCode.FORMULA_LIMIT, f"formula has more than {LIMITS.max_tokens} tokens")
    return toks


@dataclass(slots=True)
class _Frame:
    """An open parenthesis on the operator stack; `fn` is set for a call."""

    pos: int
    fn: str | None
    argc: int = 0


_StackItem = tuple[Op, int, int] | _Frame  # (op, precedence, pos) or an open paren


class _Parser:
    """Shunting-yard state machine; every loop is bounded by the token cap."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.toks = _tokenize(source)
        self.out: list[Step] = []
        self.stack: list[_StackItem] = []
        self.names: set[str] = set()
        self.depth = 0
        self.expect_operand = True

    def run(self) -> Formula:
        if not self.toks:
            raise _syntax("empty formula", 0)
        i = 0
        while i < len(self.toks):
            tok = self.toks[i]
            following = self.toks[i + 1] if i + 1 < len(self.toks) else None
            consumed = self._operand(tok, following) if self.expect_operand else self._operator(tok)
            i += consumed
        if self.expect_operand:
            raise _syntax("formula ends early", len(self.source))
        while self.stack:
            top = self.stack.pop()
            if isinstance(top, _Frame):
                raise _syntax("unclosed '('", top.pos)
            self.out.append(Step(top[0], top[2]))
        return Formula.build(self.source, tuple(self.out), frozenset(self.names))

    def _open(self, pos: int, fn: str | None) -> None:
        self.depth += 1
        if self.depth > LIMITS.max_depth:
            raise CalcError(CalcCode.FORMULA_LIMIT, "formula nested too deeply", position=pos)
        self.stack.append(_Frame(pos, fn))

    def _operand(self, tok: _Tok, following: _Tok | None) -> int:
        if tok.kind == "num":
            self.out.append(Step(Op.NUM, tok.pos, D(tok.text)))
            self.expect_operand = False
        elif tok.kind == "name" and following is not None and following.kind == "(":
            if tok.text not in FUNCTIONS:
                raise CalcError(CalcCode.UNKNOWN_FUNCTION, f"unknown function {tok.text}", position=tok.pos)
            self._open(tok.pos, tok.text)
            return 2
        elif tok.kind == "name":
            self.out.append(Step(Op.VAR, tok.pos, tok.text))
            self.names.add(tok.text)
            self.expect_operand = False
        elif tok.kind == "-":
            self.stack.append((Op.NEG, _NEG_PREC, tok.pos))
        elif tok.kind == "(":
            self._open(tok.pos, None)
        elif tok.kind != "+":  # unary plus is a no-op
            raise _syntax(f"expected a number or name, found {tok.text!r}", tok.pos)
        return 1

    def _operator(self, tok: _Tok) -> int:
        if tok.kind in _BINARY:
            self._binary(tok)
        elif tok.kind == "%":
            self.out.append(Step(Op.PCT, tok.pos))
        elif tok.kind in (")", ","):
            self._close(tok)
        else:
            raise _syntax(f"missing operator before {tok.text!r}", tok.pos)
        return 1

    def _binary(self, tok: _Tok) -> None:
        op, prec = _BINARY[tok.kind]
        right_assoc = op is Op.POW
        while self.stack and not isinstance(top := self.stack[-1], _Frame):
            if top[1] > prec or (top[1] == prec and not right_assoc):
                self.out.append(Step(top[0], top[2]))
                self.stack.pop()
            else:
                break
        self.stack.append((op, prec, tok.pos))
        self.expect_operand = True

    def _close(self, tok: _Tok) -> None:
        frame = self._pop_to_frame(tok.pos)
        if tok.kind == ",":
            if frame.fn is None:
                raise _syntax("',' outside a function call", tok.pos)
            frame.argc += 1
            self.stack.append(frame)
            self.expect_operand = True
            return
        self.depth -= 1
        if frame.fn is not None:
            argc = frame.argc + 1
            low, high = FUNCTIONS[frame.fn]
            if not low <= argc <= high:
                raise _syntax(f"{frame.fn} takes {low}..{high} arguments, got {argc}", frame.pos)
            self.out.append(Step(Op.CALL, frame.pos, frame.fn, argc))

    def _pop_to_frame(self, pos: int) -> _Frame:
        while self.stack:
            top = self.stack.pop()
            if isinstance(top, _Frame):
                return top
            self.out.append(Step(top[0], top[2]))
        raise _syntax("unmatched ')' or ','", pos)


@lru_cache(maxsize=65536)
def compile_formula(source: str) -> Formula:
    """Parse a formula (cached by its text). Raises CalcError with the offending position."""
    formula = _Parser(source).run()
    if formula.names or formula.constant is not None:
        return formula
    # fold a formula with no names to its value; if folding fails, keep it so that evaluation
    # raises with the token position
    from shasmi.engine.formula.evaluator import evaluate  # noqa: PLC0415 - avoids an import cycle

    try:
        value = evaluate(formula)
    except CalcError:
        return formula
    return Formula.build(source, (Step(Op.NUM, 0, value),), frozenset())
