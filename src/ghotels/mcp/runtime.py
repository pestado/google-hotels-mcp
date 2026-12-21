"""MCP runtime seams: one shared async client per server process."""

from __future__ import annotations

from ghotels.api import AsyncGoogleHotels

_api: AsyncGoogleHotels | None = None
_owned: bool = False


def get_api() -> AsyncGoogleHotels:
    """Return the process-wide client, creating it on first use."""
    global _api, _owned  # noqa: PLW0603 - deliberate process-wide singleton
    if _api is None:
        _api = AsyncGoogleHotels()
        _owned = True
    return _api


def set_api(api: AsyncGoogleHotels | None) -> None:
    """Swap the client (tests and embedders)."""
    global _api, _owned  # noqa: PLW0603 - deliberate process-wide singleton
    _api = api
    _owned = False


async def aclose_api() -> None:
    """Close and release the default client if owned by this runtime."""
    global _api, _owned  # noqa: PLW0603 - deliberate process-wide singleton
    if _api is not None and _owned:
        api = _api
        _api = None
        _owned = False
        await api.aclose()
