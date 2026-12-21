"""Rules that hold for the whole repo."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SHIPPED = [p for p in (ROOT / "plugins").rglob("*") if p.suffix in (".py", ".md") and "__pycache__" not in p.parts]


def test_resolve_kit_copies_are_identical():
    copies = [p.read_bytes() for p in (ROOT / "plugins").glob("*/skills/*/scripts/resolve_kit.py")]
    assert copies and len(set(copies)) == 1


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_destructive_calls_or_install_commands(path):
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        assert not re.search(r"DeleteTimelines|DeleteTrack|DeleteAllRenderJobs", text)
    if path.name != "README.md":
        assert not re.search(r"\b(pip|pipx|npx|uvx|uv|npm|winget|brew) (install|run|-)", text)
