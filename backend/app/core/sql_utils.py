from __future__ import annotations

from typing import Any

from sqlalchemy import exists, func, select


def escape_like(value: str) -> str:
    """Escape LIKE/ILIKE wildcards so user text matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def like_pattern(value: str) -> str:
    return f"%{escape_like(value)}%"


def ilike_contains(column: Any, value: str) -> Any:
    """Case-insensitive substring match with explicit escape for SQLite/PostgreSQL parity."""
    return column.ilike(like_pattern(value), escape="\\")


def json_array_contains(
    column: Any,
    value: str,
    *,
    dialect_name: str,
    case_insensitive: bool = True,
) -> Any:
    """Portable SQL predicate: JSON array column contains the given string element.

    Uses ``json_each`` on SQLite and ``json_array_elements_text`` on PostgreSQL so the
    filter runs in the database instead of materialising rows in Python.
    """
    if dialect_name == "postgresql":
        elem = func.json_array_elements_text(column).table_valued("value").alias("json_elem")
    else:
        elem = func.json_each(column).table_valued("value").alias("json_elem")
    target = value.lower() if case_insensitive else value
    elem_value = func.lower(elem.c.value) if case_insensitive else elem.c.value
    return exists(select(elem.c.value).where(elem_value == target))
