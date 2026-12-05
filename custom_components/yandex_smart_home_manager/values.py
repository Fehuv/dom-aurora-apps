"""Bounded projections of Yandex data."""

import json
import re
from hashlib import sha256
from typing import Any

_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:@-]{0,191}")


def identifier(value: Any) -> str | None:
    """Accept opaque identifiers and reject unrestricted payloads."""
    if (
        isinstance(value, str)
        and _IDENTIFIER.fullmatch(value)
        and not value.startswith(("eyJ", "Bearer", "OAuth"))
    ):
        return value
    return None


def label(value: Any) -> str | None:
    """Copy display text only. Consumers must render this as plain text."""
    if isinstance(value, str):
        return " ".join(value[:256].split()) or None
    return None


def obj(value: Any) -> dict:
    """Handle missing or different source schemas."""
    return value if isinstance(value, dict) else {}


def rows(value: Any) -> list:
    """Handle missing or different source schemas."""
    return value if isinstance(value, list) else []


def stable_id(kind: str, *parts: str) -> str:
    """Build a deterministic, scoped ID without using device names as keys."""
    digest = sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:32]
    return f"{kind}_{digest}"


def refs(value: Any) -> list[str]:
    """Accept references represented by IDs or objects."""
    return list(
        dict.fromkeys(
            key
            for item in rows(value)
            if (key := identifier(item.get("id") if isinstance(item, dict) else item))
        )
    )
