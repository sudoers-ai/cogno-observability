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


def test_the_examples_of_alerts_and_turn_audit_run():
    blocks = [block for block in re.findall(r"```python\n(.*?)```", README, re.S)
              if re.search(r"^from cogno_observability\.(alerts|turn_audit) import", block, re.M)]
    assert len(blocks) == 2
    for block in blocks:
        exec(compile(block, "README.md", "exec"), {"__name__": "readme"})
