"""Compatibility adapter for legacy XML-style tool invocations returned as assistant text."""
from __future__ import annotations

import html
import json
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

_HEADER_RE = re.compile(
    r"(?im)^\s*(?P<name>[a-zA-Z_][a-zA-Z0-9_.-]*)\s*</invoke>\s*"
)
_BLOCK_RE = re.compile(
    r"<(?P<tag>[a-zA-Z_][a-zA-Z0-9_.-]*)>(?P<body>.*?)</(?P=tag)>",
    re.IGNORECASE | re.DOTALL,
)
_ARG_RE = re.compile(
    r"<argkey>\s*(.*?)\s*</argkey>\s*<argvalue>(.*?)</argvalue>",
    re.IGNORECASE | re.DOTALL,
)


def _normalise(value: str) -> str:
    return re.sub(r"[_\-.\s]", "", str(value or "")).casefold()


def _coerce_value(raw: str, schema: Dict[str, Any]) -> Any:
    value = html.unescape(raw).strip()
    kind = schema.get("type")
    if kind in ("integer", "number", "boolean", "object", "array"):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            if kind == "integer":
                try:
                    return int(value)
                except ValueError:
                    return value
            if kind == "number":
                try:
                    return float(value)
                except ValueError:
                    return value
            if kind == "boolean":
                lowered = value.casefold()
                if lowered in ("true", "yes", "1"):
                    return True
                if lowered in ("false", "no", "0"):
                    return False
    return value


def parse_legacy_xml_tool_calls(
    content: Any,
    tool_schemas: Optional[List[Dict[str, Any]]],
) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    """Convert the observed legacy invoke marker only when it resolves to an enabled tool.

    The explicit closing invoke marker is required. Ordinary XML in prose is left untouched.
    """
    if not isinstance(content, str) or not content.strip() or not tool_schemas:
        return None

    header = _HEADER_RE.search(content)
    if not header:
        return None

    marker_name = header.group("name")
    schema_by_name: Dict[str, Dict[str, Any]] = {}
    for entry in tool_schemas:
        function = entry.get("function") if isinstance(entry, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if name:
            schema_by_name[_normalise(name)] = entry

    canonical = schema_by_name.get(_normalise(marker_name))
    if canonical is None:
        return None
    function = canonical["function"]
    canonical_name = function["name"]
    properties = function.get("parameters", {}).get("properties", {})
    property_names = {_normalise(key): key for key in properties}

    tail = content[header.end():]
    rebuilt: List[str] = []
    calls: List[Dict[str, Any]] = []
    cursor = 0

    for block in _BLOCK_RE.finditer(tail):
        if _normalise(block.group("tag")) != _normalise(marker_name):
            continue
        pairs = list(_ARG_RE.finditer(block.group("body")))
        if not pairs:
            continue

        arguments: Dict[str, Any] = {}
        for pair in pairs:
            raw_key = html.unescape(pair.group(1)).strip()
            key = property_names.get(_normalise(raw_key))
            if key is None:
                continue
            arguments[key] = _coerce_value(pair.group(2), properties.get(key, {}))

        if not arguments:
            continue

        rebuilt.append(tail[cursor:block.start()])
        cursor = block.end()
        calls.append({
            "id": uuid.uuid4().hex,
            "type": "function",
            "function": {
                "name": canonical_name,
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        })

    if not calls:
        return None

    rebuilt.append(tail[cursor:])
    cleaned = (content[:header.start()] + "".join(rebuilt))
    cleaned = re.sub(r"</invoke>", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned, calls
