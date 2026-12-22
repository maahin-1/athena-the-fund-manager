"""The repository says Python 3.11 or newer (pyproject.toml), and CI runs a newer one. A newer interpreter accepts f-strings that 3.11 does not (PEP 701: the quote of the f-string repeated
inside it, a backslash or a comment inside a replacement field), and `ast.parse(feature_version=(3, 11))` does not reject them. So this reads every Python file of `src/athena` and `tests`
with the tokenizer and refuses those forms, and also parses each file for the 3.11 grammar. A file that fails would stop every `athena` command on 3.11 at import."""
from __future__ import annotations

import ast
import io
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted(p for folder in (ROOT / "src" / "athena", ROOT / "tests") for p in folder.rglob("*.py") if "__pycache__" not in p.parts)

needs_new_tokenizer = pytest.mark.skipif(sys.version_info < (3, 12), reason="f-strings are one token before 3.12; the interpreter itself refuses these forms there")


def pep701_only_forms(source: str) -> list[str]:
    """The places where an f-string uses what only Python 3.12 allows. Needs the 3.12 tokenizer (FSTRING_START and friends)."""
    problems: list[str] = []
    open_quotes: list[str] = []  # the quote of each f-string we are inside the replacement field of
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, text, line = tok.type, tok.string, tok.start[0]
        if kind == tokenize.FSTRING_START:
            quote = text.lstrip("fFrRbBuU")
            if open_quotes and quote.startswith(open_quotes[-1][0]) and len(quote) >= len(open_quotes[-1]):
                problems.append(f"line {line}: the quote of the enclosing f-string is used again inside it")
            open_quotes.append(quote)
        elif kind == tokenize.FSTRING_END:
            open_quotes.pop()
        elif open_quotes and kind == tokenize.STRING:
            quote = text.lstrip("rRbBuUfF")
            if quote.startswith(open_quotes[-1]):
                problems.append(f"line {line}: the quote of the enclosing f-string is used again inside it")
            if "\\" in text:
                problems.append(f"line {line}: a backslash inside a replacement field")
        elif open_quotes and kind == tokenize.COMMENT:
            problems.append(f"line {line}: a comment inside a replacement field")
    return problems


@needs_new_tokenizer
def test_the_check_itself_finds_the_forms_python_311_refuses():
    bad_quote = 'x = f"{ "a".upper() }"\n'
    bad_backslash = "x = f\"{ 'a'.replace('%', '\\\\%') }\"\n"
    assert pep701_only_forms(bad_quote) and pep701_only_forms(bad_backslash)
    # the line that stopped Python 3.11 in schedule.py (both at once)
    old = 'line = f"{_quote(str(root)).replace("%", "\\\\%")} {x}"\n'
    assert len(pep701_only_forms(old)) >= 2
    fine = ["x = f\"{'a'.upper()} {1 + 1}\"\n", 'x = f"""{"a"}"""\n', "x = f'{\"a\"}'\n", 'cd = q("%").replace("%", "\\\\%")\nx = f"{cd}"\n', 'x = f"{a:>{width}} {b!r}"\n']
    for source in fine:
        assert pep701_only_forms(source) == [], source


@needs_new_tokenizer
def test_no_file_uses_a_form_of_f_string_that_python_311_refuses():
    found = {path.relative_to(ROOT).as_posix(): problems for path in FILES if (problems := pep701_only_forms(path.read_text(encoding="utf-8")))}
    assert found == {}


def test_every_file_parses_for_the_311_grammar():
    assert len(FILES) > 300
    for path in FILES:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))
