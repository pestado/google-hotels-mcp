"""Detail-mode response parsing: one enriched hotel entry.

Detail-only slots (relative to the entry; see ``entry.py`` for shared slots):

======  =====================================================================
Slot            Content
======  =====================================================================
[2][1][0][0][0]  street address
[2][2][0]        phone number
[2][29][2]       official website URL
[6][2][2]        featured provider list (per-OTA room-level offers)
[6][2][21]       organic provider list (summary-only, no room blocks)
[7][3]           sampled guest reviews
[10][0]          grouped amenity label records
[11][0]          short description
======  =====================================================================

Each featured provider carries a header row (``[0][0]`` name) and room blocks
(``room[0]`` title, ``room[2]`` rate plans): ``rate[0]`` deeplink, ``rate[1][0]``
max occupancy, ``rate[2]`` cancellation tuple, ``rate[4][4]`` per-night price,
``rate[5][4]`` total-stay price, ``rate[7]`` breakfast flag.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from ghotels.errors import ProtocolError
from ghotels.models.detail import (
    CancellationKind,
    HotelDetail,
    Rate,
    Review,
    Room,
    SummaryOffer,
)
from ghotels.parsing._pluck import google_url, pluck, positive_int
from ghotels.parsing.cancellation import cancellation_from_slot
from ghotels.parsing.entry import find_hotel_entries, parse_hotel_entry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import date

_HTML_TAG_RE: Final = re.compile(r"<[^>]+>")
_NUMBER_TOKEN_RE: Final = re.compile(r"\d+(?:[.,\s\u00a0\u202f]\d+)*")
_THOUSANDS_GROUP_LEN: Final = 3
_MAX_AMENITY_LABELS: Final = 40
_MAX_REVIEWS: Final = 5
_MIN_REVIEW_BODY_LEN: Final = 40
_MAX_AUTHOR_LEN: Final = 40
_MAX_RATING: Final = 5

_PRICE_MAX: Final = 100_000
_TOTAL_PRICE_MAX: Final = 10_000_000


@dataclass(frozen=True)
class _RoomOffer:
    room_name: str
    rate: Rate
    max_occupancy: int | None


@dataclass(frozen=True)
class _RatePlanKey:
    room_name: str
    provider: str
    cancellation_kind: CancellationKind
    breakfast_included: bool


def parse_detail_response(
    inner: Any,  # noqa: ANN401 - decoded JSON
    *,
    requested_currency: str | None = None,
    reference: date | None = None,
) -> HotelDetail:
    """Parse a single-hotel detail payload.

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
        website_url=_http_url_slot(entry, 2, 29, 2),
        rooms=_rooms(entry, currency, reference),
        summary_offers=_summary_offers(entry, currency, reference),
        amenity_labels=_amenity_labels(entry),
        reviews=_reviews(entry),
    )


def _string_slot(entry: list[Any], *path: int) -> str | None:
    value = pluck(entry, *path)
    return value if isinstance(value, str) and value else None


def _http_url_slot(entry: list[Any], *path: int) -> str | None:
    value = pluck(entry, *path)
    return value if isinstance(value, str) and value.startswith(("http://", "https://")) else None


def _rooms(entry: list[Any], currency: str, reference: date | None) -> tuple[Room, ...]:
    """Group cheapest distinct rate plans per (room, provider, cancellation, breakfast)."""
    providers = pluck(entry, 6, 2, 2)
    if not isinstance(providers, list):
        return ()

    best_by_plan: dict[_RatePlanKey, Rate] = {}
    occupancy_by_room: dict[str, int] = {}

    for provider_entry in providers:
        for offer in _iter_provider_offers(provider_entry, currency, reference):
            key = _RatePlanKey(
                room_name=offer.room_name,
                provider=offer.rate.provider,
                cancellation_kind=offer.rate.cancellation.kind,
                breakfast_included=offer.rate.breakfast_included,
            )
            existing = best_by_plan.get(key)
            if existing is None or offer.rate.price < existing.price:
                best_by_plan[key] = offer.rate
            if offer.max_occupancy is not None:
                prev = occupancy_by_room.get(offer.room_name)
                if prev is None or offer.max_occupancy > prev:
                    occupancy_by_room[offer.room_name] = offer.max_occupancy

    rates_by_room: dict[str, list[Rate]] = {}
    for plan_key, rate in best_by_plan.items():
        rates_by_room.setdefault(plan_key.room_name, []).append(rate)

    rooms = [
        Room(
            name=room_name,
            max_occupancy=occupancy_by_room.get(room_name),
            rates=tuple(sorted(rates, key=lambda r: (r.price, r.provider))),
        )
        for room_name, rates in rates_by_room.items()
    ]
    rooms.sort(key=lambda room: (room.rates[0].price, room.name))
    return tuple(rooms)


def _parse_rate_offer(
    raw: object,
    *,
    provider: str,
    room_name: str,
    currency: str,
    reference: date | None,
) -> _RoomOffer | None:
    per_night = positive_int(pluck(raw, 4, 4), ceiling=_PRICE_MAX)
    if per_night is None:
        return None
    rate = Rate(
        provider=provider,
        price=per_night,
        currency=currency,
        total_price=positive_int(pluck(raw, 5, 4), ceiling=_TOTAL_PRICE_MAX),
        cancellation=cancellation_from_slot(pluck(raw, 2), reference),
        breakfast_included=pluck(raw, 7) is True,
        booking_url=google_url(pluck(raw, 0)),
    )
    return _RoomOffer(
        room_name=room_name,
        rate=rate,
        max_occupancy=positive_int(pluck(raw, 1, 0)),
    )


def _iter_provider_offers(
    entry: object,
    currency: str,
    reference: date | None,
) -> Iterator[_RoomOffer]:
    if not isinstance(entry, list) or not entry:
        return
    provider = pluck(entry, 0, 0)
    if not isinstance(provider, str) or not provider:
        return

    for room_block in _rooms_block(entry) or ():
        if not isinstance(room_block, list):
            continue
        raw_name = pluck(room_block, 0)
        if not isinstance(raw_name, str) or not (room_name := " ".join(raw_name.split())):
            continue
        rates = pluck(room_block, 2)
        if not isinstance(rates, list):
            continue
        for raw_rate in rates:
            offer = _parse_rate_offer(
                raw_rate,
                provider=provider,
                room_name=room_name,
                currency=currency,
                reference=reference,
            )
            if offer is not None:
                yield offer


def _rooms_block(entry: list[Any]) -> list[Any] | None:
    """First post-header element whose head looks like a room-name string."""
    for candidate in entry[1:]:
        if isinstance(candidate, list) and isinstance(pluck(candidate, 0, 0), str):
            return candidate
    return None


def _parse_mixed_separators(token: str) -> int | None:
    dec = "," if token.rfind(",") > token.rfind(".") else "."
    thou = "." if dec == "," else ","
    whole, frac = token.rsplit(dec, 1)
    if thou in frac or not all(len(p) == _THOUSANDS_GROUP_LEN for p in whole.split(thou)[1:]):
        return None
    return round(float(f"{whole.replace(thou, '')}.{frac}"))


def _parse_single_separator(token: str, sep: str) -> int | None:
    parts = token.split(sep)
    if len(parts) > 2:  # noqa: PLR2004 - multiple thousands groups
        return (
            int("".join(parts)) if all(len(p) == _THOUSANDS_GROUP_LEN for p in parts[1:]) else None
        )
    if len(parts[1]) == _THOUSANDS_GROUP_LEN and len(parts[0]) <= _THOUSANDS_GROUP_LEN:
        return int(parts[0] + parts[1])
    if len(parts[1]) in (1, 2):
        return round(float(f"{parts[0]}.{parts[1]}"))
    return None


def _parse_numeric_string(text: str) -> int | None:
    """Parse a formatted currency amount (US or EU separators); ``None`` if ambiguous."""
    tokens = _NUMBER_TOKEN_RE.findall(text)
    if len(tokens) != 1:
        return None
    token = re.sub(r"[\s\u00a0\u202f]+", "", tokens[0])
    has_comma, has_dot = "," in token, "." in token
    if has_comma and has_dot:
        amount = _parse_mixed_separators(token)
    elif has_comma or has_dot:
        amount = _parse_single_separator(token, "," if has_comma else ".")
    else:
        amount = int(token)
    return amount if amount is not None and amount > 0 else None


def _parse_display_price(slot: object) -> int | None:
    """Parse a positive integer price from ``[formatted_str, ...]`` or numeric slot ``[4]``."""
    if not isinstance(slot, list) or not slot:
        return None
    numeric = positive_int(pluck(slot, 4), ceiling=_TOTAL_PRICE_MAX)
    if numeric is not None:
        return numeric
    return _parse_numeric_string(slot[0]) if isinstance(slot[0], str) else None


def _parse_summary_offer(
    item: object, currency: str, reference: date | None
) -> SummaryOffer | None:
    if not isinstance(item, list):
        return None
    provider = pluck(item, 0, 0)
    if not isinstance(provider, str) or not provider:
        return None
    price = _parse_display_price(pluck(item, 12, 4))
    if price is None:
        return None
    return SummaryOffer(
        provider=provider,
        price=price,
        currency=currency,
        total_price=_parse_display_price(pluck(item, 12, 5)),
        is_official=pluck(item, 0, 5) is True,
        cancellation=cancellation_from_slot(pluck(item, 12, 12, 1), reference),
        booking_url=google_url(pluck(item, 0, 2)),
    )


def _summary_offers(
    entry: list[Any], currency: str, reference: date | None
) -> tuple[SummaryOffer, ...]:
    """Extract property-level organic providers from ``[6][2][21]``, sorted cheapest first."""
    providers = pluck(entry, 6, 2, 21)
    if not isinstance(providers, list):
        return ()
    offers = [
        offer
        for item in providers
        if (offer := _parse_summary_offer(item, currency, reference)) is not None
    ]
    offers.sort(key=lambda o: (o.price, o.provider))
    return tuple(offers)


def _amenity_labels(entry: list[Any]) -> tuple[str, ...]:
    """Read the grouped label records at [10][0]."""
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
    """Join a ``[[text, highlighted], ...]`` segment list into one string."""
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
    """Extract one sampled review."""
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
