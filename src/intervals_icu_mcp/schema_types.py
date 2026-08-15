"""Flexible numeric parameter types for MCP tool signatures.

Some MCP clients serialize integers and floats as JSON strings. Strict
JSON-schema validation of ``int | None`` (the Pydantic default for an
``Optional[int]`` parameter) then rejects those values with errors like
``'2640' is not valid under any of the given schemas``.

We expose ``FlexInt`` / ``FlexFloat`` type aliases that advertise
``integer | string | null`` in the generated schema and coerce the value
back to a real Python number via a Pydantic BeforeValidator. Use these in
tool signatures wherever the parameter is optional or could plausibly be
sent as a string by a naive client.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator

__all__ = [
    "FlexInt",
    "FlexFloat",
    "FlexIntRequired",
    "FlexFloatRequired",
]


def _to_int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        if value.strip() == "":
            return None
        return int(float(value))
    raise ValueError(f"cannot coerce {value!r} to int")


def _to_float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        if value.strip() == "":
            return None
        return float(value)
    raise ValueError(f"cannot coerce {value!r} to float")


def _to_int_required(value: Any) -> int:
    out = _to_int_or_none(value)
    if out is None:
        raise ValueError("value is required")
    return out


def _to_float_required(value: Any) -> float:
    out = _to_float_or_none(value)
    if out is None:
        raise ValueError("value is required")
    return out


# Optional integer: accepts int, float, numeric str, or null.
FlexInt = Annotated[int | str | None, BeforeValidator(_to_int_or_none)]

# Optional float: accepts int, float, numeric str, or null.
FlexFloat = Annotated[float | str | None, BeforeValidator(_to_float_or_none)]

# Required integer: accepts int, float, or numeric str (never null).
FlexIntRequired = Annotated[int | str | float, BeforeValidator(_to_int_required)]

# Required float: accepts int, float, or numeric str (never null).
FlexFloatRequired = Annotated[float | str | int, BeforeValidator(_to_float_required)]
