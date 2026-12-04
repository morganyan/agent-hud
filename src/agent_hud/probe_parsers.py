"""Pure response parsers for local model backends."""

from __future__ import annotations

import json
import unicodedata


def ollama_loaded(body: bytes) -> tuple[bool, str | None] | None:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return None
    if not data["models"]:
        return False, None
    first = data["models"][0]
    if isinstance(first, dict):
        for key in ("name", "model"):
            value = first.get(key)
            if isinstance(value, str):
                name = "".join(c for c in value if not unicodedata.category(c).startswith("C"))
                name = name.strip()[:48]
                if name:
                    return True, name
    return True, None
