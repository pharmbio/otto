"""The sandbox must not trip over ordinary Python.

Two things a real run on 2026-12-22 hit, both of which cost the agent a call
and a retry:

- ``log = "..."`` was refused, because the interpreter protects every name in
  ``BASE_PYTHON_TOOLS`` — including ``log``, ``sum``, ``max``, ``type`` and two
  dozen other words a person would use as a variable. Python itself lets these
  be shadowed; only the agent's own tools are worth protecting.
- ``import csv`` was refused. It is in the standard library and the skills ask
  the agent to write CSV evidence tables.
"""

from __future__ import annotations

import pytest

from core.tools.python_executor import python_executor


def run(code: str) -> tuple[bool, str]:
    """``(ok, text)``. The tool answers with its output, or an error dict."""
    answer = python_executor.func(code)
    if isinstance(answer, dict) and answer.get("ok") is False:
        return False, str(answer.get("error"))
    return True, str(answer)


SHADOWABLE = ["log", "sum", "max", "min", "round", "type", "list", "filter", "next"]


@pytest.mark.parametrize("name", SHADOWABLE)
def test_an_ordinary_word_can_be_a_variable(name: str) -> None:
    ok, text = run(f"{name} = 'text'\nprint({name})")
    assert ok, text
    assert "text" in text


def test_a_real_tool_is_still_protected() -> None:
    """The guard stays for anything that is not an ordinary builtin."""
    from backend import local_python_executor as interp

    assert "print" not in interp.SHADOWABLE_TOOLS
    assert interp.SHADOWABLE_TOOLS < frozenset(interp.BASE_PYTHON_TOOLS)


def test_print_is_still_protected() -> None:
    """Shadowing it would silently swallow the agent's own output."""
    ok, text = run("print = 1")
    assert not ok
    assert "erase" in text


# One module per category of "the agent is writing files, tables, text or
# numbers". Adding them one incident at a time is how the list grew holes:
# three separate runs each lost a call to a different missing stdlib name.
@pytest.mark.parametrize("module", [
    "csv", "io", "textwrap", "base64", "hashlib", "glob", "fnmatch", "tempfile",
    "difflib", "pprint", "shlex", "uuid", "struct", "array", "gzip", "zipfile",
    "decimal", "fractions", "numbers", "cmath", "copy", "functools", "operator",
    "heapq", "bisect", "dataclasses", "enum", "typing", "abc", "contextlib",
    "calendar", "zoneinfo",
])
def test_a_harmless_stdlib_module_can_be_imported(module: str) -> None:
    ok, text = run(f"import {module}\nprint('imported', {module})")
    assert ok, text
    assert "imported" in text


# The boundary: starting a process, reaching the network outside `requests`
# and `httpx`, loading code, or reaching into the interpreter. These are what
# the allow-list is actually for.
@pytest.mark.parametrize("module", [
    "subprocess", "multiprocessing", "pty", "socket", "ssl", "urllib", "http",
    "ftplib", "smtplib", "ctypes", "importlib", "runpy", "pickle", "marshal",
    "shutil", "inspect", "builtins", "gc",
])
def test_the_modules_that_matter_are_still_blocked(module: str) -> None:
    ok, text = run(f"import {module}")
    assert not ok
    assert "not allowed" in text
