from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from shasmi.engine.errors import CalcCode, CalcError
from shasmi.engine.formula import LIMITS, compile_formula, evaluate, solve_variables


def ev(src: str, **env: str) -> Decimal:
    return evaluate(compile_formula(src), {k.upper(): Decimal(v) for k, v in env.items()})


@pytest.mark.parametrize(
    ("src", "want"),
    [
        ("0.35", "0.35"),
        ("0.08*1.1", "0.088"),
        ("2.5 * 1.05 / thk", "17.5"),
        ("-2^2", "-4"),
        ("2^-2", "0.25"),
        ("2^3^2", "512"),
        ("(1+2)*3", "9"),
        ("5%", "0.05"),
        ("(1+1)%*100", "2"),
        ("--3", "3"),
        ("+3", "3"),
        ("min(3, 1, 2) + max(1, 4)", "5"),
        ("abs(-2.5)", "2.5"),
        ("ceil(1.01) + floor(1.99)", "3"),
        ("round(2.665, 2)", "2.67"),
        ("round(-2.665, 2)", "-2.67"),
        ("round(2.5)", "3"),
        ("1/3*3", "0." + "9" * 50),
    ],
)
def test_values(src: str, want: str) -> None:
    assert ev(src, thk="0.15") == Decimal(want)


@pytest.mark.parametrize(
    ("src", "code", "pos"),
    [
        ("1/0", CalcCode.DIVISION_BY_ZERO, 1),
        ("2 + x", CalcCode.UNKNOWN_NAME, 4),
        ("foo(1)", CalcCode.UNKNOWN_FUNCTION, 0),
        ("1 +", CalcCode.FORMULA_SYNTAX, 3),
        ("(1", CalcCode.FORMULA_SYNTAX, 0),
        ("1)", CalcCode.FORMULA_SYNTAX, 1),
        ("1 2", CalcCode.FORMULA_SYNTAX, 2),
        ("1.2.3", CalcCode.FORMULA_SYNTAX, 0),
        ("1e5", CalcCode.FORMULA_SYNTAX, 1),
        ("2 $ 3", CalcCode.FORMULA_SYNTAX, 2),
        ("abs(1, 2)", CalcCode.FORMULA_SYNTAX, 0),
        ("min()", CalcCode.FORMULA_SYNTAX, 4),
        ("1, 2", CalcCode.FORMULA_SYNTAX, 1),
        ("2^11", CalcCode.FORMULA_LIMIT, 1),
        ("2^0.5", CalcCode.FORMULA_LIMIT, 1),
        ("0^-1", CalcCode.DIVISION_BY_ZERO, 1),
        ("round(1, 11)", CalcCode.FORMULA_LIMIT, 0),
        ("10^10*10^10*10^10*10", CalcCode.OVERFLOW, 11),
        ("", CalcCode.FORMULA_SYNTAX, 0),
    ],
)
def test_errors_point_at_the_token(src: str, code: CalcCode, pos: int) -> None:
    with pytest.raises(CalcError) as info:
        ev(src)
    assert info.value.code is code
    assert info.value.position == pos
    assert info.value.problem_type.status == 422


def test_caps() -> None:
    with pytest.raises(CalcError) as info:
        compile_formula("1" * (LIMITS.max_length + 1))
    assert info.value.code is CalcCode.FORMULA_LIMIT
    with pytest.raises(CalcError) as info:
        compile_formula("+".join(["1"] * 260))
    assert info.value.code is CalcCode.FORMULA_LIMIT
    with pytest.raises(CalcError) as info:
        compile_formula("(" * 33 + "1" + ")" * 33)
    assert info.value.code is CalcCode.FORMULA_LIMIT
    assert ev("(" * 32 + "1" + ")" * 32) == 1
    assert ev("-" * 400 + "1") == 1  # long unary chains are iterative, not recursive


def test_names_are_case_insensitive_and_listed() -> None:
    f = compile_formula("Thk * w + THK")
    assert f.names == {"THK", "W"}
    assert ev("Thk * w + THK", THK="2", W="3") == 8


def test_exact_product_before_rounding() -> None:
    # (20,8) x (20,8): exact at prec 50, no early rounding (backend audit E2)
    a, b = "999999999999.99999999", "999999999999.99999999"
    assert ev(f"{a}*{b}") == Decimal("999999999999999999980000.0000000000000001")


def test_solve_variables_orders_and_finds_cycles() -> None:
    defs = {k: compile_formula(v) for k, v in {"A": "B*2", "B": "C+1", "C": "0.5", "D": "A+given"}.items()}
    assert solve_variables(defs, {"GIVEN": Decimal(10)}) == {
        "A": Decimal("3.0"),
        "B": Decimal("1.5"),
        "C": Decimal("0.5"),
        "D": Decimal("13.0"),
    }
    loop = {k: compile_formula(v) for k, v in {"A": "B", "B": "C", "C": "A", "E": "1"}.items()}
    with pytest.raises(CalcError) as info:
        solve_variables(loop)
    assert info.value.code is CalcCode.CYCLE
    assert "A, B, C" in (info.value.detail or "")
    with pytest.raises(CalcError) as info:
        solve_variables({"A": compile_formula("A+1")})
    assert info.value.code is CalcCode.CYCLE
    with pytest.raises(CalcError) as info:
        solve_variables({"A": compile_formula("1/0")})
    assert info.value.subject == "A"


# --- properties -------------------------------------------------------------------------------

_ints = st.integers(min_value=-999, max_value=999)


@st.composite
def _expr(draw: st.DrawFn, depth: int = 0) -> tuple[str, Fraction]:
    if depth > 4 or draw(st.booleans()):
        n = draw(_ints)
        return (f"({n})" if n < 0 else str(n)), Fraction(n)
    left_src, left = draw(_expr(depth + 1))
    right_src, right = draw(_expr(depth + 1))
    op = draw(st.sampled_from("+-*/"))
    if op == "/" and right == 0:
        op = "+"
    value = {"+": left + right, "-": left - right, "*": left * right, "/": left / right if right else 0}[op]
    return f"({left_src} {op} {right_src})", value


@given(_expr())
@settings(max_examples=300)
def test_matches_exact_fractions(case: tuple[str, Fraction]) -> None:
    src, want = case
    got = ev(src)
    # prec 50: exact unless a non-terminating division happened; then within 1e-40 relative
    assert abs(Fraction(got) - want) <= abs(want) * Fraction(1, 10**40) + Fraction(1, 10**40)


@given(st.text(alphabet="0123456789.+-*/^%(),abcxyMINAXmin _$", max_size=80))
@settings(max_examples=500)
def test_fuzz_only_calc_errors(src: str) -> None:
    try:
        ev(src, a="1", b="2", c="0", x="3", y="4")
    except CalcError as exc:
        assert exc.code in set(CalcCode)


@given(st.text(max_size=60))
@settings(max_examples=300)
def test_fuzz_any_text(src: str) -> None:
    try:
        compile_formula(src)
    except CalcError:
        pass
