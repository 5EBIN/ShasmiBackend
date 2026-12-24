"""Tests for tools/registry/gen_registry.py (track T3)."""

from __future__ import annotations

import importlib.util
import json
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "tools" / "registry" / "gen_registry.py"
SCHEMA = REPO / "docs" / "registry" / "registry.schema.json"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_registry", TOOL)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_registry"] = mod
    spec.loader.exec_module(mod)
    return mod


reg = _load()

BODY = """
    total = 0
    for item in items:
        if item.qty > 0:
            total = total + item.qty * item.rate
        else:
            total = total - 1
    return round(total, 2)
"""


def write(root: Path, rel: str, src: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(src).lstrip(), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write(tmp_path, "src/app/__init__.py", '"""App."""\nfrom .money import D\n')
    write(
        tmp_path,
        "src/app/money.py",
        '''
        """Money."""
        __all__ = ["D", "Ledger"]

        def D(value: str) -> int:
            """Parse a value."""
            return int(value)

        def _helper() -> None:
            pass

        class Ledger:
            """A ledger."""

            def add(self, value: str) -> int:
                """Add a value."""
                return self.norm(D(value))

            def norm(self, v: int) -> int:
                return v
        ''',
    )
    write(
        tmp_path,
        "src/app/api.py",
        '''
        """API."""
        import app.money as m
        from app import D

        def make(router):
            """Build routes."""
            @router.get("/v1/things")
            def things() -> int:
                """List things."""
                return D("1") + m.D("2")
            return things
        ''',
    )
    return tmp_path


def by_name(symbols: list, qual: str):  # type: ignore[no-untyped-def]
    return next(s for s in symbols if s.qualname == qual)


def test_extracts_kinds_lines_docs_and_exports(repo: Path) -> None:
    syms = reg.build(repo)
    d = by_name(syms, "app.money.D")
    assert (d.kind, d.file, d.line, d.doc, d.exported) == (
        "function",
        "src/app/money.py",
        4,
        "Parse a value.",
        True,
    )
    assert d.signature == "(value: str) -> int"
    assert by_name(syms, "app.money._helper").exported is False
    assert by_name(syms, "app.money.Ledger").kind == "class"
    assert by_name(syms, "app.money.Ledger.add").kind == "method"
    route = by_name(syms, "app.api.make.things")
    assert route.kind == "route" and route.route == {"method": "GET", "path": "/v1/things"}


def test_calls_resolve_through_imports_reexports_and_self(repo: Path) -> None:
    syms = reg.build(repo)
    assert by_name(syms, "app.money.Ledger.add").calls == ["py:app.money.D", "py:app.money.Ledger.norm"]
    assert by_name(syms, "app.api.make.things").calls == ["py:app.money.D"]  # via package re-export and alias
    assert by_name(syms, "app.money.D").called_by == ["py:app.api.make.things", "py:app.money.Ledger.add"]
    assert by_name(syms, "app.api.make").calls == []  # nested route's calls belong to the route


def test_output_is_deterministic_and_matches_schema_keys(repo: Path) -> None:
    a = reg.render_json(reg.build(repo))
    b = reg.render_json(reg.build(repo))
    assert a == b
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))["$defs"]["symbol"]
    for record in json.loads(a)["symbols"]:
        assert set(schema["required"]) <= set(record) <= set(schema["properties"])


def test_structural_duplicate_fails_and_allow_comment_passes(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", f"def line_total(items):\n{BODY}")
    write(
        tmp_path,
        "src/b.py",
        f'"""B."""\ndef sum_rates(rows):\n    """Other doc."""{BODY.replace("items", "rows")}',
    )
    errors = reg.find_duplicates(reg.build(tmp_path))
    assert len(errors) == 1
    assert errors[0].startswith(
        "DUPLICATE src/b.py:2 b.sum_rates() has the same body as src/a.py:1 a.line_total()"
    )
    assert "registry-allow-duplicate" in errors[0] and "Re-run:" in errors[0]
    write(
        tmp_path,
        "src/b.py",
        f"# registry-allow-duplicate: kept apart for the print module\ndef sum_rates(rows):\n{BODY}",
    )
    assert reg.find_duplicates(reg.build(tmp_path)) == []


def test_different_attribute_or_operator_is_not_a_duplicate(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", f"def f(items):\n{BODY}")
    write(tmp_path, "src/b.py", f"def g(items):\n{BODY.replace('item.rate', 'item.cost')}")
    write(tmp_path, "src/c.py", f"def h(items):\n{BODY.replace('total + item', 'total - item')}")
    assert reg.find_duplicates(reg.build(tmp_path)) == []


def test_small_bodies_and_stubs_are_ignored(tmp_path: Path) -> None:
    write(
        tmp_path,
        "src/a.py",
        "def f(x):\n    return x + 1\n\ndef g(y):\n    return y + 1\n\ndef h():\n    ...\n",
    )
    syms = reg.build(tmp_path)
    assert all(s.ast_hash is None for s in syms)
    assert reg.find_duplicates(syms) == []


def test_near_duplicate_warns_only_for_new_symbols(repo: Path) -> None:
    write(
        repo,
        "src/app/more.py",
        '"""More."""\ndef parse_value(value: str) -> int:\n    """Parse a value."""\n    return 0\n',
    )
    write(
        repo,
        "src/app/other.py",
        '"""O."""\ndef parse_values(value: str) -> int:\n    """Parse a value."""\n    return 1\n',
    )
    syms = reg.build(repo)
    known = {s.id for s in syms} - {"py:app.other.parse_values"}
    warnings = reg.find_near(syms, known)
    assert len(warnings) == 1 and warnings[0].startswith("NEAR src/app/other.py:2 app.other.parse_values()")
    assert "app.more.parse_value()" in warnings[0]
    assert reg.find_near(syms, {s.id for s in syms}) == []


def test_same_name_methods_are_not_near_duplicates(tmp_path: Path) -> None:
    src = (
        'class {c}:\n    def get(self, key: str) -> str:\n        """Get a value by key."""\n'
        "        return key\n"
    )
    write(tmp_path, "src/a.py", src.format(c="Port"))
    write(tmp_path, "src/b.py", src.format(c="Fake"))
    assert reg.find_near(reg.build(tmp_path), set()) == []


def test_check_fails_when_stale_then_passes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = ["--root", str(repo)]
    assert reg.main([*root, "--check"]) == 1
    assert "STALE docs/registry/registry.json, docs/registry/CODE_REGISTRY.md" in capsys.readouterr().err
    assert reg.main(root) == 0
    assert reg.main([*root, "--check"]) == 0
    write(repo, "src/app/new.py", '"""N."""\ndef fresh() -> None:\n    """New."""\n')
    assert reg.main([*root, "--check"]) == 1
    assert "+1 -0 symbols: py:app.new.fresh" in capsys.readouterr().err


def test_check_fails_on_duplicate_even_when_current(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, "src/a.py", f"def f(items):\n{BODY}\n\ndef g(rows):\n{BODY.replace('items', 'rows')}")
    root = ["--root", str(tmp_path)]
    assert reg.main(root) == 0
    assert reg.main([*root, "--check"]) == 1
    assert "DUPLICATE src/a.py:" in capsys.readouterr().err


def test_find_and_who_calls(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = ["--root", str(repo)]
    reg.main(root)
    capsys.readouterr()
    assert reg.main([*root, "find", "parse value"]) == 0
    assert capsys.readouterr().out.splitlines()[0].split()[1] == "src/app/money.py:4"
    assert reg.main([*root, "who-calls", "D"]) == 0
    out = capsys.readouterr().out
    assert "app.money.D (src/app/money.py:4): 2 caller(s)" in out
    assert "src/app/money.py:14  app.money.Ledger.add" in out
    assert reg.main([*root, "who-calls", "nope"]) == 1


def test_markdown_lists_routes_and_escapes_pipes(repo: Path) -> None:
    md = reg.render_md(reg.build(repo))
    assert "| GET | `/v1/things` | app.api.make.things | src/app/api.py |" in md
    write(repo, "src/app/u.py", '"""U."""\ndef u(x: int | None) -> None:\n    """Doc."""\n')
    assert r"`(x: int \| None) -> None`" in reg.render_md(reg.build(repo))


def test_committed_files_ignore_line_moves_and_body_edits(repo: Path) -> None:
    """Only adding, removing, renaming, re-signing or re-documenting a symbol changes the files."""
    before = reg.outputs(reg.build(repo), repo / "out")
    money = repo / "src/app/money.py"
    text = money.read_text(encoding="utf-8")
    edited = text.replace('"""Money."""\n', '"""Money."""\n\n\nX = 1\n').replace(
        "return int(value)", "n = int(value)\n    return n + 0"
    )
    money.write_text(edited, encoding="utf-8")
    assert reg.outputs(reg.build(repo), repo / "out") == before
    money.write_text(
        edited.replace("def D(value: str)", "def D(value: str, base: int = 10)"), encoding="utf-8"
    )
    assert reg.outputs(reg.build(repo), repo / "out") != before
    assert "line" not in json.loads(reg.render_json(reg.build(repo)))["symbols"][0]
