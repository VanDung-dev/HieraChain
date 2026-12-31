"""
Channel query utilities — PyArrow-based event filtering and expression building.
"""

import logging
from collections.abc import Callable, Mapping
from typing import cast

import pyarrow as pa
import pyarrow.compute as pc

from hierachain.core.block import Block

logger = logging.getLogger(__name__)


def _filter_block_events(
    block: Block, filter_func: Callable[[Mapping[str, object]], bool], filter_expr: pc.Expression | None
) -> list[dict[str, object]]:
    if filter_expr is not None:
        try:
            filtered_events = block.filter_events(filter_expr)
            return [e for e in filtered_events if filter_func(e)]
        except (pa.ArrowInvalid, pa.ArrowTypeError, ValueError) as e:
            logger.error("Failed to filter block with Arrow: %s", e)

    return [event for event in block.to_event_list() if filter_func(event)]


def _build_query_expression(query_params: Mapping[str, object]) -> pc.Expression | None:
    try:
        filters = []
        param_map = {
            "event_type": "event",
            "entity_id": "entity_id",
            "start_time": "timestamp",
            "end_time": "timestamp",
        }

        for param, field in param_map.items():
            if param in query_params:
                filters.append(_build_single_filter(field, param, query_params[param]))

        if not filters:
            return None

        expr: pc.Expression = filters[0]
        for f in filters[1:]:
            expr = expr & f
        return expr
    except (KeyError, TypeError, ValueError):
        return None


def _build_single_filter(field: str, param: str, value: object) -> pc.Expression:
    if param == "start_time":
        return pc.field(field) >= value
    if param == "end_time":
        return pc.field(field) <= value
    return pc.field(field) == value


def _parse_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None


def _parse_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _detail_values_equal(actual: object, expected: object) -> bool:
    actual_bool = _parse_bool(actual)
    expected_bool = _parse_bool(expected)
    if actual_bool is not None or expected_bool is not None:
        return actual_bool is not None and expected_bool is not None and actual_bool == expected_bool
    actual_number = _parse_number(actual)
    expected_number = _parse_number(expected)
    if actual_number is not None or expected_number is not None:
        return (
            actual_number is not None
            and expected_number is not None
            and actual_number == expected_number
        )
    if isinstance(actual, str) and isinstance(expected, str):
        return actual == expected
    return actual == expected


def _check_details_match(event: Mapping[str, object], key: str, value: object) -> bool:
    detail_key = key.split(".", 1)[1]
    details = event.get("details", {})
    if not isinstance(details, Mapping):
        return False
    if detail_key not in details:
        return False
    actual_val = details.get(detail_key)

    if not isinstance(value, dict):
        return _detail_values_equal(actual_val, value)

    return _evaluate_operators(actual_val, value)


def _evaluate_operators(actual_val: object, operators: Mapping[str, object]) -> bool:
    op_map: dict[str, Callable[[float, float], bool]] = {
        "gt": lambda v, target: v > target,
        "lt": lambda v, target: v < target,
        "gte": lambda v, target: v >= target,
        "lte": lambda v, target: v <= target,
    }
    if not operators or any(op not in op_map for op in operators):
        return False
    actual_number = _parse_number(actual_val)
    if actual_number is None:
        return False
    for op, target_val in operators.items():
        target_number = _parse_number(target_val)
        if target_number is None:
            return False
        if not op_map[op](actual_number, target_number):
            return False
    return True


def _check_event_match(event: Mapping[str, object], key: str, value: object) -> bool:
    if key == "event_type":
        return event.get("event") == value
    if key == "entity_id":
        return event.get("entity_id") == value
    if key == "start_time":
        return cast(float, event.get("timestamp", 0)) >= cast(float, value)
    if key == "end_time":
        return cast(float, event.get("timestamp", 0)) <= cast(float, value)
    if key.startswith("details."):
        return _check_details_match(event, key, value)
    return True


def _create_query_filter(query_params: Mapping[str, object]) -> Callable[[Mapping[str, object]], bool]:
    def event_filter(event: Mapping[str, object]) -> bool:
        return all(
            _check_event_match(event, k, v)
            for k, v in query_params.items()
            if k != "limit"
        )

    return event_filter
