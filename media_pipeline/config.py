"""Load the public example configuration or an explicit JSON file."""

import json
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parent.parent / "config" / "pipeline.example.json"


def load_config(path=None):
    """Return a fresh configuration dictionary."""
    with Path(path or EXAMPLE).open(encoding="utf-8") as stream:
        return json.load(stream)
