"""Typed result projection (filtering and compacting) prior to JSON serialization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from ghotels.models.detail import CancellationKind, HotelDetail, Room

if TYPE_CHECKING:
    from ghotels.api import EnrichedHotel
    from ghotels.models.hotel import Hotel

_COMPACT_MAX_NEARBY: Final = 5
_COMPACT_MAX_SUMMARY_OFFERS: Final = 5
_REFUNDABLE_KINDS: Final = frozenset({CancellationKind.FREE, CancellationKind.FREE_UNTIL})


@dataclass(frozen=True)
class ProjectionOptions:
    """View options applied to domain models before envelope serialization."""

    compact: bool = False
    refundable_only: bool = False
    max_rooms: int | None = None
    max_rates_per_room: int | None = None


def _compact_hotel_fields(hotel: Hotel) -> dict[str, Any]:
    return {
        "image_urls": (),
        "nearby": hotel.nearby[:_COMPACT_MAX_NEARBY],
        "rating": hotel.rating.model_copy(update={"histogram": {}}) if hotel.rating else None,
    }


def project_hotel(hotel: Hotel, options: ProjectionOptions) -> Hotel:
    """Apply compact projection to a list-view :class:`Hotel`."""
    if not options.compact:
        return hotel
    return hotel.model_copy(update=_compact_hotel_fields(hotel))


def _filter_rooms(
    rooms: tuple[Room, ...],
    *,
    refundable_only: bool,
    max_rooms: int | None,
    max_rates_per_room: int | None,
) -> tuple[Room, ...]:
    if max_rooms is not None and max_rooms <= 0:
        return ()
    projected: list[Room] = []
    for room in rooms:
        rates = room.rates
        if refundable_only:
            rates = tuple(r for r in rates if r.cancellation.kind in _REFUNDABLE_KINDS)
            if not rates:
                continue
        if max_rates_per_room is not None:
            rates = rates[:max_rates_per_room]
        projected.append(room if rates is room.rates else room.model_copy(update={"rates": rates}))
        if max_rooms is not None and len(projected) == max_rooms:
            break
    return tuple(projected)


def project_detail(detail: HotelDetail, options: ProjectionOptions) -> HotelDetail:
    """Apply room/rate filtering and compact projection to a :class:`HotelDetail`."""
    updates: dict[str, Any] = {}
    if (
        options.refundable_only
        or options.max_rooms is not None
        or options.max_rates_per_room is not None
    ):
        updates["rooms"] = _filter_rooms(
            detail.rooms,
            refundable_only=options.refundable_only,
            max_rooms=options.max_rooms,
            max_rates_per_room=options.max_rates_per_room,
        )
    if options.compact:
        updates.update(_compact_hotel_fields(detail))
        updates["summary_offers"] = detail.summary_offers[:_COMPACT_MAX_SUMMARY_OFFERS]
    return detail.model_copy(update=updates) if updates else detail


def project_enriched(item: EnrichedHotel, options: ProjectionOptions) -> EnrichedHotel:
    """Apply projection to one :class:`EnrichedHotel` outcome."""
    from ghotels.api import EnrichedHotel  # noqa: PLC0415 - avoid circular import

    return EnrichedHotel(
        hotel=project_hotel(item.hotel, options),
        detail=project_detail(item.detail, options) if item.detail else None,
        error=item.error,
        retryable=item.retryable,
    )
