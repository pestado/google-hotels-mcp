"""Detail-mode response parsing: one enriched hotel entry.

Detail-only slots (relative to the entry; see ``entry.py`` for the shared
slots):

======  =====================================================================
Slot            Content
======  =====================================================================
[2][1][0][0][0]  street address
[2][2][0]        phone number
[6][2][2]        featured provider list (per-OTA room-level offers)
[6][2][21]       organic provider list (summary-only offers, no room blocks)
[7][3]           sampled guest reviews
[10][0]          grouped amenity label records
[11][0]          short description
======  =====================================================================

Featured provider entries carry a header row (``[0]`` → name at ``[0][0]``,
deeplink path at ``[0][2]``) followed by room blocks (``room[0]`` → OTA room
title, ``room[2]`` → list of rate plans). Each rate plan exposes:

- ``rate[0]``: per-rate booking deeplink path (falls back to provider header)
- ``rate[1][0]``: max occupancy integer
- ``rate[2]``: structured cancellation tuple
- ``rate[4][4]``: rounded per-night price integer
- ``rate[5][4]``: rounded total-stay price integer
- ``rate[7]``: ``True`` when breakfast is included
"""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING, Any, Final

from ghotels.errors import ProtocolError
from ghotels.models.detail import Cancellation, HotelDetail, Rate, Review, Room
from ghotels.parsing._pluck import pluck
from ghotels.parsing.cancellation import cancellation_from_slot
from ghotels.parsing.entry import find_hotel_entries, parse_hotel_entry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import date

_HTML_TAG_RE: Final = re.compile(r"<[^>]+>")
_MAX_AMENITY_LABELS: Final = 40
_MAX_REVIEWS: Final = 5
_MIN_REVIEW_BODY_LEN: Final = 40
_MAX_AUTHOR_LEN: Final = 40
_MAX_RATING: Final = 5
_FALLBACK_ROOM_NAME: Final = "Standard Room"

#: Sanity bands for integer price slots.
#: Dedicated rate slots (`rate[4][4]`, `rate[5][4]`) allow low hostel/dorm rates
#: down to 1 unit of currency; the heuristic header-row fallback keeps a higher
#: floor so small non-price integers are not misread as prices.
_RATE_PRICE_MIN: Final = 1
_HEADER_PRICE_MIN: Final = 20
_PRICE_MAX: Final = 100_000
_TOTAL_PRICE_MAX: Final = 10_000_000


def parse_detail_response(
    inner: Any,  # noqa: ANN401 - decoded JSON
    *,
    requested_currency: str | None = None,
    reference: date | None = None,
) -> HotelDetail:
    """Parse a single-hotel detail payload.

    Detail responses omit the list-view price pair that normally carries the
    currency, so ``requested_currency`` labels rates with the currency the
    request asked for. ``reference`` (the stay's check-in date) anchors
    yearless cancellation deadlines — see :mod:`ghotels.parsing.cancellation`.

    Raises:
        ProtocolError: the payload contains no parseable hotel entry.
    """
    entries = find_hotel_entries(inner)
    if not entries:
        msg = "detail response contains no hotel entry"
        raise ProtocolError(msg)
    entry = entries[0]
    base = parse_hotel_entry(entry)
    if base is None:
        msg = "detail response's hotel entry failed to parse"
        raise ProtocolError(msg)

    currency = (base.price.currency if base.price else None) or requested_currency or "USD"

    return HotelDetail(
        **base.model_dump(),
        description=_string_slot(entry, 11, 0),
        address=_string_slot(entry, 2, 1, 0, 0, 0),
        phone=_string_slot(entry, 2, 2, 0),
        rooms=_rooms(entry, currency, reference),
        amenity_labels=_amenity_labels(entry),
        reviews=_reviews(entry),
    )


def _string_slot(entry: list[Any], *path: int) -> str | None:
    value = pluck(entry, *path)
    return value if isinstance(value, str) and value else None


def _booking_url(deeplink: object) -> str | None:
    if isinstance(deeplink, str) and deeplink.startswith("/"):
        return f"https://www.google.com{deeplink}"
    return None


def _valid_int(value: object, *, low: int, high: int) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
        return value
    return None


def _rooms(entry: list[Any], currency: str, reference: date | None) -> tuple[Room, ...]:
    """Build rooms grouped by OTA room name across featured providers.

    Each provider contributes its cheapest offer per room type; identical room
    names across providers are grouped together. Providers that omit room
    blocks fall back to their header price under ``"Standard Room"``.
    Rooms and their rates are sorted cheapest first.
    """
    providers = pluck(entry, 6, 2, 2)
    if not isinstance(providers, list):
        return ()

    grouped_rates: dict[str, list[Rate]] = {}
    grouped_occupancy: dict[str, int] = {}

    for provider_entry in providers:
        for room_name, rate, max_occupancy in _provider_room_rates(
            provider_entry, currency, reference
        ):
            grouped_rates.setdefault(room_name, []).append(rate)
            if max_occupancy is not None:
                prev = grouped_occupancy.get(room_name)
                if prev is None or max_occupancy > prev:
                    grouped_occupancy[room_name] = max_occupancy

    rooms: list[Room] = []
    for room_name, rates in grouped_rates.items():
        rates.sort(key=lambda r: (r.price, r.provider))
        rooms.append(
            Room(
                name=room_name,
                max_occupancy=grouped_occupancy.get(room_name),
                rates=tuple(rates),
            )
        )
    rooms.sort(key=lambda room: (room.rates[0].price, room.name))
    return tuple(rooms)


def _provider_room_rates(
    entry: Any,  # noqa: ANN401 - decoded JSON
    currency: str,
    reference: date | None,
) -> list[tuple[str, Rate, int | None]]:
    """Extract one provider's cheapest offer per room name."""
    if not isinstance(entry, list) or not entry:
        return []
    provider = pluck(entry, 0, 0)
    if not isinstance(provider, str) or not provider:
        return []

    provider_url = _booking_url(pluck(entry, 0, 2))
    room_blocks = _rooms_block(entry)
    if room_blocks:
        best_by_room: dict[str, tuple[Rate, int | None]] = {}
        for room_block in room_blocks:
            extracted = _cheapest_rate_for_room(
                room_block,
                provider=provider,
                currency=currency,
                provider_url=provider_url,
                reference=reference,
            )
            if extracted is None:
                continue
            room_name, rate, occupancy = extracted
            existing = best_by_room.get(room_name)
            if existing is None or rate.price < existing[0].price:
                best_by_room[room_name] = (rate, occupancy)
            elif existing[1] is None and occupancy is not None:
                best_by_room[room_name] = (existing[0], occupancy)
        if best_by_room:
            return [(name, rate, occ) for name, (rate, occ) in best_by_room.items()]

    fallback_price = _header_price(pluck(entry, 0))
    if fallback_price is None:
        return []
    return [
        (
            _FALLBACK_ROOM_NAME,
            Rate(
                provider=provider,
                price=fallback_price,
                currency=currency,
                cancellation=Cancellation(),
                booking_url=provider_url,
            ),
            None,
        )
    ]


def _rooms_block(entry: list[Any]) -> list[Any] | None:
    """First post-header element whose head looks like a room-name string."""
    for candidate in entry[1:]:
        if isinstance(candidate, list) and isinstance(pluck(candidate, 0, 0), str):
            return candidate
    return None


def _cheapest_rate_for_room(
    room_block: object,
    *,
    provider: str,
    currency: str,
    provider_url: str | None,
    reference: date | None,
) -> tuple[str, Rate, int | None] | None:
    """Extract the cheapest valid rate plan and occupancy from one room block."""
    if not isinstance(room_block, list):
        return None
    raw_name = pluck(room_block, 0)
    room_name = (
        " ".join(raw_name.split())
        if isinstance(raw_name, str) and raw_name.strip()
        else _FALLBACK_ROOM_NAME
    )

    rates = pluck(room_block, 2, default=[])
    if not isinstance(rates, list):
        return None

    best_rate: Rate | None = None
    max_occupancy: int | None = None
    for rate in rates:
        per_night = _valid_int(pluck(rate, 4, 4), low=_RATE_PRICE_MIN, high=_PRICE_MAX)
        if per_night is None:
            continue
        occupancy = _valid_int(pluck(rate, 1, 0), low=1, high=50)
        if occupancy is not None and (max_occupancy is None or occupancy > max_occupancy):
            max_occupancy = occupancy
        if best_rate is None or per_night < best_rate.price:
            best_rate = Rate(
                provider=provider,
                price=per_night,
                currency=currency,
                total_price=_valid_int(
                    pluck(rate, 5, 4), low=_RATE_PRICE_MIN, high=_TOTAL_PRICE_MAX
                ),
                cancellation=cancellation_from_slot(pluck(rate, 2), reference),
                breakfast_included=pluck(rate, 7) is True,
                booking_url=_booking_url(pluck(rate, 0)) or provider_url,
            )

    if best_rate is None:
        return None
    return room_name, best_rate, max_occupancy


def _header_price(header: Any) -> int | None:  # noqa: ANN401 - decoded JSON
    """Fallback: the first price-like integer in the provider header row."""
    if not isinstance(header, list):
        return None
    for element in header:
        price = _valid_int(element, low=_HEADER_PRICE_MIN, high=_PRICE_MAX)
        if price is not None:
            return price
    return None


def _amenity_labels(entry: list[Any]) -> tuple[str, ...]:
    """Read the grouped label records at [10][0].

    Only the documented record positions are read — sibling branches carry
    search snippets and nearby business names that a naive string sweep
    would misreport as amenities.
    """
    groups = pluck(entry, 10, 0)
    if not isinstance(groups, list):
        return ()
    labels: list[str] = []
    seen: set[str] = set()
    for group in groups:
        records = pluck(group, 1)
        if not isinstance(records, list):
            continue
        for record in records:
            raw = pluck(record, 0)
            if not isinstance(raw, str):
                continue
            label = " ".join(_HTML_TAG_RE.sub("", html.unescape(raw)).split())
            if not label or label.casefold() in seen:
                continue
            seen.add(label.casefold())
            labels.append(label)
            if len(labels) == _MAX_AMENITY_LABELS:
                return tuple(labels)
    return tuple(labels)


def _reviews(entry: list[Any]) -> tuple[Review, ...]:
    block = pluck(entry, 7, 3)
    if not isinstance(block, list):
        return ()
    return tuple(
        review for review_entry in block[:_MAX_REVIEWS] if (review := _review(review_entry))
    )


def _flatten(node: object) -> Iterator[object]:
    """Depth-first scalars of a nested list (booleans excluded)."""
    if isinstance(node, list):
        for child in node:
            yield from _flatten(child)
    elif not isinstance(node, bool):
        yield node


def _segmented_body(node: object) -> str | None:
    """Join a ``[[text, highlighted], ...]`` segment list into one string.

    This is the shape live responses use for sampled review text; the
    boolean marks Google's keyword highlighting.
    """
    if not isinstance(node, list) or not node:
        return None
    segments: list[str] = []
    for item in node:
        if not (
            isinstance(item, list)
            and len(item) == 2  # noqa: PLR2004 - [text, flag] pair
            and isinstance(item[0], str)
            and isinstance(item[1], bool)
        ):
            return None
        segments.append(item[0])
    return "".join(segments).strip()


def _review(entry: object) -> Review | None:
    """Extract one sampled review.

    The live shape is ``[segmented_body, [avatar...], author]``; older
    captures carry a flat mix of scalars, so a heuristic sweep backs up the
    structured read.
    """
    if not isinstance(entry, list):
        return None
    body = _segmented_body(pluck(entry, 0))
    author = entry[2] if len(entry) > 2 and isinstance(entry[2], str) else None  # noqa: PLR2004
    rating: int | None = None

    for scalar in _flatten(entry):
        if rating is None and isinstance(scalar, int) and 1 <= scalar <= _MAX_RATING:
            rating = scalar
        elif isinstance(scalar, str):
            if body is None and len(scalar) > _MIN_REVIEW_BODY_LEN:
                body = scalar
            elif (
                author is None
                and 2 <= len(scalar) <= _MAX_AUTHOR_LEN  # noqa: PLR2004 - plausible name length
                and scalar[0].isupper()
            ):
                author = scalar

    if body is None:
        return None
    return Review(author=author, rating=rating, body=body)
