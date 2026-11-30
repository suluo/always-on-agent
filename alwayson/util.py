"""Small shared helpers: time, ids, json and text handling."""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    """ISO-8601 in UTC with millisecond precision (lexicographically sortable)."""
    dt = dt or utcnow()
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def now_iso() -> str:
    return iso()


def later_iso(seconds: float) -> str:
    return iso(utcnow() + timedelta(seconds=seconds))


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def seconds_between(a: str, b: str) -> float:
    return max(0.0, (parse_iso(b) - parse_iso(a)).total_seconds())


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def uj(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def clip(text: str, limit: int = 160, marker: str = "…") -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + marker


def compact_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def token_estimate(text: str) -> int:
    """Cheap token estimate that works for mixed Chinese/English text."""
    return max(1, len(text or "") // 3)


def strip_json_fence(text: str) -> str:
    """Extract the first JSON object or array from a model answer."""
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    if text and text[0] in "[{":
        return text
    start = min(
        [i for i in (text.find("{"), text.find("[")) if i >= 0],
        default=-1,
    )
    if start < 0:
        return text
    # Walk forward to the matching bracket.
    pairs = {"{": "}", "[": "]"}
    opening = text[start]
    closing = pairs[opening]
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opening:
            depth += 1
        elif ch == closing:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]


def _balanced_json_from(text: str, start: int) -> str | None:
    opening = text[start]
    if opening not in "[{":
        return None
    closing = "}" if opening == "{" else "]"
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def parse_json_loose(text: str) -> Any:
    """Parse JSON even when a model prepends chatter such as ``[router decisions]``.

    It first tries the whole (fence-stripped) answer, then every balanced
    ``{...}``/``[...]`` candidate in order and returns the first that parses.
    """
    if not text:
        return None
    cleaned = strip_json_fence(text).strip()
    candidates = [cleaned]
    for index, char in enumerate(cleaned):
        if char not in "[{":
            continue
        candidate = _balanced_json_from(cleaned, index)
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except (TypeError, ValueError):
            continue
    return None
