"""``LOGGING.md`` lists every line the package writes, and nothing it does not write."""

from __future__ import annotations

import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "cogno_observability"

_EVENT = re.compile(r"\bevent=([a-z][a-z0-9_]*)")
_ROW = re.compile(r"^\| (`cogno_observability[^|]*)\| ([^|]*)\|[^|]*\|$", re.M)


def _docstrings(tree: ast.AST) -> set:
    return {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)}


def written() -> set:
    """``(module, event)`` for every message in the source, docstrings and comments left out."""
    found = set()
    for path in PACKAGE.rglob("*.py"):
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstrings(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                found |= {(module, event) for event in _EVENT.findall(node.value)}
    return found


def listed(text: str) -> set:
    """``(logger, event)`` for every row: the first name of the logger's cell, and each name the event's
    cell opens with."""
    found = set()
    for logger, events in _ROW.findall(text):
        name = re.findall(r"`([a-z_.]+)`", logger)[0]
        opening = re.match(r"(?:`[a-z0-9_]+`(?: / )?)+", events)
        found |= {(name, event) for event in re.findall(r"`([a-z0-9_]+)`", opening.group(0))}
    return found


def test_the_catalogue_and_the_source_say_the_same():
    assert listed((ROOT / "LOGGING.md").read_text(encoding="utf-8")) == written()


def test_the_reader_of_the_catalogue_reads():
    text = "| `cogno_observability.x` | `first` / `second`: a `value` | INFO |\n"
    assert listed(text) == {("cogno_observability.x", "first"), ("cogno_observability.x", "second")}
    assert ("cogno_observability.prompt_capture", "prompt_capture_swept") in written()
