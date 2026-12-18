"""Canonical JSON envelopes shared by the CLI and the MCP server.

Both surfaces emit the same shapes, defined once here:

- success: ``{"ok": true, "kind": ..., "query": {...}, "count": N, "results": [...]}``
- error:   ``{"ok": false, "kind": ..., "error": {"type", "message", "retryable"}}``
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from ghotels.errors import GHotelsError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from ghotels.api import EnrichedHotel

_COMPACT_MAX_NEARBY: Final = 5


def dump_model(
    model: BaseModel,
    *,
    compact: bool = False,
    max_rooms: int | None = None,
) -> dict[str, Any]:
    """JSON-safe dict for a domain model, with deterministic amenity order."""
    data = model.model_dump(mode="json")
    if isinstance(data.get("amenities"), list):
        data["amenities"] = sorted(data["amenities"])
    if max_rooms is not None and isinstance(data.get("rooms"), list):
        data["rooms"] = data["rooms"][:max_rooms]
    if compact:
        data.pop("image_urls", None)
        if isinstance(data.get("nearby"), list):
            data["nearby"] = data["nearby"][:_COMPACT_MAX_NEARBY]
        if isinstance(data.get("rating"), dict):
            data["rating"].pop("histogram", None)
    return data


def dump_enriched(
    item: EnrichedHotel,
    *,
    compact: bool = False,
    max_rooms: int | None = None,
) -> dict[str, Any]:
    """JSON-safe dict for one enrichment outcome."""
    if compact and item.detail is not None:
        return {
            "ok": True,
            "detail": dump_model(item.detail, compact=True, max_rooms=max_rooms),
        }
    return {
        "ok": item.ok,
        "hotel": dump_model(item.hotel, compact=compact),
        "detail": (
            dump_model(item.detail, compact=compact, max_rooms=max_rooms) if item.detail else None
        ),
        "error": item.error,
        "retryable": item.retryable,
    }


def success_envelope(
    kind: str, query: dict[str, Any], results: list[dict[str, Any]]
) -> dict[str, Any]:
    """Wrap results in the canonical success shape."""
    return {"ok": True, "kind": kind, "query": query, "count": len(results), "results": results}


def error_envelope(kind: str, error: Exception) -> dict[str, Any]:
    """Wrap a failure in the canonical error shape."""
    retryable = error.retryable if isinstance(error, GHotelsError) else False
    return {
        "ok": False,
        "kind": kind,
        "error": {
            "type": type(error).__name__,
            "message": str(error),
            "retryable": retryable,
        },
    }
