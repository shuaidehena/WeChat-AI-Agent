from pathlib import Path
from functools import lru_cache


@lru_cache(maxsize=2)
def load_prompt(name):
    if name not in ("person_model", "reply"):
        raise ValueError("Unknown prompt")
    return Path(__file__).with_name(name + ".md").read_text(encoding="utf-8")
