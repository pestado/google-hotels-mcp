"""Safe traversal and primitive guards for Google's nested JSON payloads."""

from __future__ import annotations

from typing import Any, TypeGuard


def pluck(tree: Any, *path: int, default: Any = None) -> Any:  # noqa: ANN401 - arbitrary decoded JSON
    """Follow ``path`` indices into ``tree``; return ``default`` on any miss."""
    current = tree
    try:
        for index in path:
            current = current[index]
    except (IndexError, KeyError, TypeError):
        return default
    return current


def is_int(value: object) -> TypeGuard[int]:
    """True for ints, excluding bools."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: object) -> TypeGuard[int | float]:
    """True for ints or floats, excluding bools."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def positive_int(value: object, *, ceiling: int | None = None) -> int | None:
    """Return ``value`` if it is a positive int (<= ``ceiling`` when given), else ``None``."""
    if not is_int(value) or value < 1:
        return None
    if ceiling is not None and value > ceiling:
        return None
    return value


def pluck_str(tree: Any, *path: int) -> str | None:  # noqa: ANN401 - arbitrary decoded JSON
    """Return the value at ``path`` if it is a non-empty string, else ``None``."""
    value = pluck(tree, *path)
    return value if isinstance(value, str) and value else None


def google_url(deeplink: object) -> str | None:
    """Resolve a root-relative Google path to an absolute ``https://www.google.com`` URL."""
    if isinstance(deeplink, str) and deeplink.startswith("/"):
        return f"https://www.google.com{deeplink}"
    return None
