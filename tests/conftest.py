import sys
from pathlib import Path

for scripts in (Path(__file__).parents[1] / "plugins").glob("*/skills/*/scripts"):
    sys.path.insert(0, str(scripts))  # every plugin has its own identical resolve_kit.py
