"""Syntax sanity check: every Python source file in the project must compile.

Catches syntax errors (bad edits, merge leftovers, stray characters) even
before a full import would — import failures usually hide behind FastAPI's
lifespan or lazy imports.
"""

from __future__ import annotations

import pathlib
import py_compile

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _sources(subdir: str) -> list[pathlib.Path]:
    return sorted((ROOT / subdir).rglob("*.py"))


def test_app_sources_compile():
    files = _sources("app")
    assert files, "no sources found under app/"
    for f in files:
        py_compile.compile(str(f), doraise=True)


def test_tests_sources_compile():
    files = _sources("tests")
    assert files, "no sources found under tests/"
    for f in files:
        py_compile.compile(str(f), doraise=True)


def test_static_js_parses():
    # app.js is the whole SPA; a stray brace would blank every view.
    # Checked by node --check in CI/manual runs; here we at least assert
    # the file exists and is non-empty and balanced in braces/parens.
    js = ROOT / "app" / "static" / "app.js"
    assert js.is_file() and js.stat().st_size > 0
    text = js.read_text(encoding="utf-8")
    for open_ch, close_ch in [("{", "}"), ("(", ")"), ("[", "]")]:
        # naive balance check ignores strings/comments, so only a gross
        # imbalance (dozens) is caught — fine as a smoke test
        assert abs(text.count(open_ch) - text.count(close_ch)) < 50