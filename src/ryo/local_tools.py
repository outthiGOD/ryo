"""Bounded, inline-only data and timezone tools. No user paths, subprocesses or external APIs."""
from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_TEXT = 65536


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "additionalProperties": False,
            **({"required": list(required)} if required else {})}


TEXT = {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}
ZONE = {"type": "string", "minLength": 1, "maxLength": 80,
        "description": "IANA zone, e.g. Europe/Moscow, America/New_York, or UTC."}


def zone(name):
    if not re.fullmatch(r"(?:UTC|GMT|[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z][A-Za-z0-9_+-]*)+)", name):
        raise ValueError("Expected an IANA zone such as Europe/Moscow, or UTC.")
    if name.startswith(("posix/", "right/")):
        raise ValueError("Use a canonical time zone name.")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("Unknown zone; check its spelling and installed system tzdata.") from exc


def stamp(instant, place):
    local = instant.astimezone(zone(place))
    return {"timezone": place, "local": local.isoformat(), "utc": instant.astimezone(timezone.utc).isoformat(),
            "fold": local.fold}


def now(timezone_name="UTC"):
    return stamp(datetime.now(timezone.utc), timezone_name)


def convert_time(timestamp, timezone_name):
    # A numeric offset identifies the instant even when a local clock is repeated or skipped.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", timestamp):
        raise ValueError("Expected an ISO timestamp with an explicit UTC offset or Z.")
    try:
        return stamp(datetime.fromisoformat(timestamp), timezone_name)
    except OverflowError as exc:
        raise ValueError("Date is outside the supported range.") from exc


def csv_summary(text, delimiter=","):
    """First nonempty record is the header. Never return individual cells."""
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), delimiter=delimiter, strict=True)
    rows = (row for row in reader if row)
    try:
        header = next(rows, [])
        if not header:
            raise ValueError("CSV contains no header record.")
        normalized = [value.strip() for value in header]
        count = bad = empty = 0
        for row in rows:
            count += 1
            bad += len(row) != len(header)
            empty += sum(not cell.strip() for cell in row)
        named = [col for col in normalized if col]
        return {"columns": len(header), "data_rows": count, "rows_with_wrong_width": bad,
                "empty_header_cells": len(header) - len(named), "repeated_header_names": len(named) - len(set(named)),
                "empty_data_cells": empty}
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV near physical line {reader.line_num}.") from exc


def bounded_json(text, **kwargs):
    """Apply a parser-independent nesting limit before entering the recursive decoder."""
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == chr(92):
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > 64:
                raise ValueError("JSON exceeds 64 levels of nesting.")
        elif char in "]}":
            depth = max(0, depth - 1)
    return json.loads(text, **kwargs)


def json_summary(text):
    """Count nodes by type, not keys or values; don't turn decimals into floating point."""
    def object_pairs(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj):
            raise ValueError("Ambiguous JSON: duplicate object key.")
        return obj

    def nonfinite(_value):
        raise ValueError("NaN and Infinity are not JSON numbers.")

    number = object()
    try:
        root = bounded_json(text, object_pairs_hook=object_pairs, parse_constant=nonfinite,
                          parse_float=lambda _: number, parse_int=lambda _: number)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON at line {exc.lineno}, column {exc.colno}.") from exc
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep.") from exc
    names = {list: "array", dict: "object", bool: "boolean", type(None): "null", str: "string", object: "number"}
    counts = Counter()
    pending = [(root, 0)]
    depth = 0
    while pending:
        node, level = pending.pop()
        counts[names[type(node)]] += 1
        depth = max(depth, level)
        if isinstance(node, (dict, list)):
            pending.extend((child, level + 1) for child in (node.values() if isinstance(node, dict) else node))
    return {"root_type": names[type(root)], "node_counts": dict(counts), "max_depth": depth}


# One source of truth for client discovery and runtime validation. Each field is a bounded string.
TOOLS = {
    "ryo-time": {
        "now": ("Current date and time in an IANA zone (UTC by default).", now, schema({"timezone_name": ZONE})),
        "convert_time": ("Convert one timestamp with explicit UTC offset to an IANA zone.", convert_time,
                         schema({"timestamp": {"type": "string", "maxLength": 40}, "timezone_name": ZONE},
                                ("timestamp", "timezone_name"))),
    },
    "ryo-data": {
        "csv_summary": ("Count rows, columns, empty cells and width mismatches in CSV text; no cell contents returned.",
                        csv_summary, schema({"text": TEXT, "delimiter": {"type": "string", "enum": [",", ";", "\t", "|"]}}, ("text",))),
        "json_summary": ("Validate JSON text and count structural types and depth without returning keys or values.",
                         json_summary, schema({"text": TEXT}, ("text",))),
    },
}


def valid_args(args, spec):
    props = spec["properties"]
    return (isinstance(args, dict) and not (args.keys() - props.keys())
            and all(k in args for k in spec.get("required", ()))
            and all(isinstance(v, str) and props[k].get("minLength", 0) <= len(v) <= props[k].get("maxLength", MAX_TEXT)
                    and ("enum" not in props[k] or v in props[k]["enum"]) for k, v in args.items()))
