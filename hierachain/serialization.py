"""Standard-library JSON with finite numbers and deterministic digest bytes."""

import json
import math
from collections.abc import Callable
from typing import NoReturn, TypeAlias, cast

JSONObject: TypeAlias = dict[str, "JSONValue"]
JSONValue: TypeAlias = str | int | float | bool | None | list["JSONValue"] | JSONObject


def dumps_json(
    value: object,
    *,
    sort_keys: bool = False,
    indent: int | None = None,
    default: Callable[[object], object] | None = None,
) -> str:
    """Encode JSON values without silently converting non-finite numbers."""
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=sort_keys,
        separators=(",", ":") if indent is None else None, indent=indent, default=default,
    )


def _reject_constant(value: str) -> NoReturn:
    raise json.JSONDecodeError("Non-finite numbers are not valid JSON", value, 0)


def _parse_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _reject_constant(value)
    return number


def loads_json(value: str | bytes | bytearray) -> JSONValue:
    """Decode JSON, preserving Python integers and rejecting non-finite floats."""
    return cast(JSONValue, json.loads(value, parse_constant=_reject_constant, parse_float=_parse_float))


def require_json_object(value: JSONValue) -> JSONObject:
    if not isinstance(value, dict):
        raise TypeError("Expected a JSON object")
    return value


def require_json_string(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Expected a JSON string")
    return value


def dumps_canonical_json(value: object, *, default: Callable[[object], object] | None = None) -> bytes:
    """Encode sorted, compact JSON for hashes and signatures."""
    return dumps_json(value, sort_keys=True, default=default).encode("utf-8")
