"""The README names every package of the library and links every guide: what is not there is not found."""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_every_package_has_its_line():
    packages = {path.parent.name for path in (ROOT / "cogno_observability").glob("*/__init__.py")}
    assert packages >= {"alerts", "turn_audit"}
    assert packages <= set(re.findall(r"^\| `([a-z_]+)` \|", README, re.M))


def test_every_guide_is_linked_and_every_link_is_a_guide():
    linked = set(re.findall(r"\]\(docs/([A-Z_]+\.md)", README))
    assert linked == {path.name for path in (ROOT / "docs").glob("*.md")}
