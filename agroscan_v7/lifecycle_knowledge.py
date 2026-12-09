"""Source-attributed physiological context for an established growth phase."""

from functools import lru_cache
import json
from pathlib import Path

REFERENCE = Path(__file__).with_name("knowledge") / "lifecycle-v1.json"


@lru_cache(maxsize=1)
def reference():
    return json.loads(REFERENCE.read_bytes())


def phase_note(crop, code):
    """Select crop-specific context by a two-digit BBCH established elsewhere."""
    book = reference()
    if not code or crop not in book["crops"]:
        return None
    for phases, (source, physiology, nutrition) in book["crops"][crop].items():
        if code[0] in phases:
            return {"physiology": physiology, "nutrition": nutrition,
                    "source": book["basis"][source], "revision": book["version"]}
    return None
