"""The shared hotel-entry walker.

Both response modes carry hotels as large position-encoded lists ("entries",
~48 slots). Search responses contain many; detail responses contain one
enriched entry. This module locates entries anywhere in the payload tree and
converts them into :class:`~ghotels.models.hotel.Hotel` snapshots.

Slot map (relative to an entry; see also ``docs/PROTOCOL.md``):

======  =====================================================================
Slot    Content
======  =====================================================================
[1]     hotel name (str)
[2][0]  ``[lat, lng]`` float pair — the structural anchor for detection
[2]     also hosts category ratings, check-in/out times, nearby places
[3]     ``["N-star hotel", N]``
[5]     image URL(s)
[6]     pricing block: ``[6][1][3]`` = currency, ``[6][1][4]`` = rate-date
        window, ``[6][2][1][4]`` = headline per-night price, ``[6][2][44]`` =
        ``[base_total, tax_total, fee_total, grand_total]``
[7]     review summary: ``[[overall, count], [histogram triples], ...]``
[9]     Maps feature id (fid)
[10]    amenities as ``[available: bool, wire_id: int]`` pairs
[12]    more image URLs
[20]    entity key (base64 protobuf; embeds the KGMID)
[25]    numeric google hotel id
======  =====================================================================
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from ghotels.models.hotel import (
    CategoryScore,
    Hotel,
    NearbyPlace,
    PriceSnapshot,
    RatingSummary,
)
from ghotels.parsing._pluck import is_int, is_number, pluck
from ghotels.protocol.ids import AMENITY_BY_ID

_MIN_ENTRY_LEN: Final = 20
_COORD_PAIR_LEN: Final = 2
_MAX_IMAGES: Final = 10
_MAX_NEARBY: Final = 20
_MAX_STAR: Final = 5
_BREAKDOWN_LEN: Final = 4

_CATEGORY_LABELS: Final = {1: "location", 2: "rooms", 3: "service", 4: "cleanliness", 5: "value"}
_TRAVEL_MODES: Final = {0: "walk", 1: "drive", 2: "transit", 3: "bike"}

_LEADING_INT_RE: Final = re.compile(r"(\d+)")


@dataclass(frozen=True)
class _Coordinates:
    latitude: float
    longitude: float


@dataclass(frozen=True)
class _PriceBreakdown:
    total_amount: int
    taxes_and_fees: int


@dataclass(frozen=True)
class _RateWindow:
    check_in: date
    check_out: date


@dataclass(frozen=True)
class _EntryMetadata:
    categories: list[CategoryScore]
    check_in_time: str | None
    check_out_time: str | None
    nearby: tuple[NearbyPlace, ...]


def extract_kgmid(entity_key: str) -> str | None:
    """Pull the ``/g/...`` or ``/m/...`` KGMID out of a base64 entity key."""
    padded = entity_key + "=" * (-len(entity_key) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded)
    except (binascii.Error, ValueError):
        return None
    for marker in (b"/g/", b"/m/"):
        start = raw.find(marker)
        if start < 0:
            continue
        end = start
        while end < len(raw) and 32 <= raw[end] < 127:  # noqa: PLR2004 - printable ASCII range
            end += 1
        return raw[start:end].decode("ascii")
    return None


def _is_hotel_entry(node: object) -> bool:
    """Structural test: name at [1], coords at [2][0], an id at [9] or [20]."""
    if not isinstance(node, list) or len(node) < _MIN_ENTRY_LEN:
        return False
    name = pluck(node, 1)
    if not isinstance(name, str) or not name:
        return False
    fid = pluck(node, 9)
    entity_key = pluck(node, 20)
    has_id = (isinstance(fid, str) and fid) or (isinstance(entity_key, str) and entity_key)
    if not has_id:
        return False
    coords = pluck(node, 2, 0)
    return (
        isinstance(coords, list)
        and len(coords) == _COORD_PAIR_LEN
        and all(is_number(c) for c in coords)
    )


def find_hotel_entries(tree: Any) -> list[list[Any]]:  # noqa: ANN401 - decoded JSON
    """Collect every subtree that structurally looks like a hotel entry."""
    found: list[list[Any]] = []

    def descend(node: object) -> None:
        if _is_hotel_entry(node):
            found.append(node)  # type: ignore[arg-type]  # narrowed by _is_hotel_entry
            return
        if isinstance(node, list):
            for child in node:
                descend(child)
        elif isinstance(node, dict):
            for child in node.values():
                descend(child)

    descend(tree)
    return found


def parse_hotel_entry(entry: list[Any]) -> Hotel | None:
    """Convert one raw entry into a :class:`Hotel`; ``None`` if nameless."""
    name = pluck(entry, 1)
    if not isinstance(name, str) or not name:
        return None

    entity_key = _string_at(entry, 20)
    coords = _coordinates(entry)
    meta = _entry_metadata(entry)

    return Hotel(
        name=name,
        entity_key=entity_key,
        kgmid=extract_kgmid(entity_key) if entity_key else None,
        fid=_string_at(entry, 9),
        google_hotel_id=_string_at(entry, 25),
        latitude=coords.latitude if coords else None,
        longitude=coords.longitude if coords else None,
        star_class=_star_class(entry),
        star_class_label=_star_class_label(entry),
        price=_price_snapshot(entry),
        rating=_rating_summary(entry, meta.categories),
        amenities=_amenity_set(entry),
        check_in_time=meta.check_in_time,
        check_out_time=meta.check_out_time,
        nearby=meta.nearby,
        image_urls=tuple(_image_urls(entry)),
    )


def _string_at(entry: list[Any], index: int) -> str | None:
    value = pluck(entry, index)
    return value if isinstance(value, str) and value else None


def _coordinates(entry: list[Any]) -> _Coordinates | None:
    pair = pluck(entry, 2, 0)
    if isinstance(pair, list) and len(pair) == _COORD_PAIR_LEN:
        lat, lng = pair
        if is_number(lat) and is_number(lng):
            return _Coordinates(latitude=float(lat), longitude=float(lng))
    return None


def _star_class(entry: list[Any]) -> int | None:
    stars = pluck(entry, 3, 1)
    return stars if is_int(stars) and 1 <= stars <= _MAX_STAR else None


def _star_class_label(entry: list[Any]) -> str | None:
    block = pluck(entry, 3)
    if not isinstance(block, list) or len(block) < 2:  # noqa: PLR2004 - [label, stars] pair
        return None
    return block[0] if isinstance(block[0], str) else None


def _price_breakdown(entry: list[Any]) -> _PriceBreakdown | None:
    """Read ``[base, tax, fee, grand_total]`` at ``[6][2][44]``."""
    raw = pluck(entry, 6, 2, 44)
    if not (isinstance(raw, list) and len(raw) >= _BREAKDOWN_LEN):
        return None
    if not all(is_number(v) for v in raw[:_BREAKDOWN_LEN]):
        return None
    _, tax, fee, grand_total = raw[:_BREAKDOWN_LEN]
    if grand_total <= 0 or tax < 0 or fee < 0:
        return None
    return _PriceBreakdown(total_amount=round(grand_total), taxes_and_fees=round(tax + fee))


def _price_snapshot(entry: list[Any]) -> PriceSnapshot | None:
    """Assemble headline pricing from ``[6]``; ``None`` when no rate is present."""
    display = pluck(entry, 6, 2, 1, 4)
    if not is_number(display) or display <= 0:
        return None
    currency = pluck(entry, 6, 1, 3)
    if not isinstance(currency, str) or not currency:
        return None

    window = _rate_window(pluck(entry, 6, 1, 4))
    breakdown = _price_breakdown(entry)
    return PriceSnapshot(
        amount=round(display),
        currency=currency,
        total_amount=breakdown.total_amount if breakdown else None,
        taxes_and_fees=breakdown.taxes_and_fees if breakdown else None,
        check_in=window.check_in if window else None,
        check_out=window.check_out if window else None,
    )


def _rate_window(block: object) -> _RateWindow | None:
    if not (isinstance(block, list) and len(block) >= 2):  # noqa: PLR2004 - [in, out] pair
        return None
    dates: list[date] = []
    for ymd in block[:2]:
        if not (isinstance(ymd, list) and len(ymd) == 3 and all(is_int(x) for x in ymd)):  # noqa: PLR2004 - [Y, M, D]
            return None
        try:
            dates.append(date(*ymd))
        except ValueError:
            return None
    return _RateWindow(check_in=dates[0], check_out=dates[1])


def _rating_summary(entry: list[Any], categories: list[CategoryScore]) -> RatingSummary | None:
    block = pluck(entry, 7)
    score: float | None = None
    count: int | None = None
    histogram: dict[int, int] = {}

    head = pluck(block, 0)
    if isinstance(head, list) and len(head) >= 2:  # noqa: PLR2004 - [score, count] pair
        if is_number(head[0]):
            score = float(head[0])
        if is_int(head[1]):
            count = head[1]

    triples = pluck(block, 1, 0)
    if isinstance(triples, list):
        for triple in triples:
            if (
                isinstance(triple, list)
                and len(triple) >= 3  # noqa: PLR2004 - [stars, pct, count]
                and is_int(triple[0])
                and is_int(triple[2])
            ):
                histogram[triple[0]] = triple[2]

    if score is None and count is None and not histogram and not categories:
        return None
    return RatingSummary(
        score=score, review_count=count, histogram=histogram, categories=categories
    )


def _amenity_set(entry: list[Any]) -> frozenset[Any]:
    """Collect available amenities from the ``[available, wire_id]`` pairs at [10]."""
    amenities = set()

    def descend(node: object) -> None:
        if not isinstance(node, list):
            return
        if len(node) >= 2 and isinstance(node[0], bool) and is_int(node[1]):  # noqa: PLR2004 - [flag, id] pair
            if node[0] and (amenity := AMENITY_BY_ID.get(node[1])):
                amenities.add(amenity)
            return
        for child in node:
            descend(child)

    descend(pluck(entry, 10))
    return frozenset(amenities)


def _image_urls(entry: list[Any]) -> list[str]:
    urls: list[str] = []

    def descend(node: object) -> None:
        if len(urls) >= _MAX_IMAGES:
            return
        if isinstance(node, str) and node.startswith("http"):
            urls.append(node)
        elif isinstance(node, list):
            for child in node:
                descend(child)

    for slot in (12, 5):
        descend(pluck(entry, slot))
        if len(urls) >= _MAX_IMAGES:
            break
    return urls[:_MAX_IMAGES]


def _is_category_block(node: list[Any]) -> bool:
    return len(node) >= 3 and all(  # noqa: PLR2004 - at least 3 of the 5 categories
        isinstance(item, list)
        and len(item) == 2  # noqa: PLR2004 - [id, "score"] pair
        and is_int(item[0])
        and 1 <= item[0] <= 5  # noqa: PLR2004 - category id range
        and isinstance(item[1], str)
        for item in node
    )


def _category_scores(node: list[Any]) -> list[CategoryScore]:
    scores: list[CategoryScore] = []
    for category_id, score_text in node:
        try:
            score = float(score_text)
        except ValueError:
            continue
        label = _CATEGORY_LABELS.get(category_id, f"category_{category_id}")
        scores.append(CategoryScore(label=label, score=score))
    return scores


def _is_time_pair(node: list[Any]) -> bool:
    return (
        len(node) == 2  # noqa: PLR2004 - [in, out] pair
        and all(isinstance(item, str) for item in node)
        and any(token in node[0] for token in ("AM", "PM"))
        and any(token in node[1] for token in ("AM", "PM"))
    )


def _nearby_place(node: list[Any]) -> NearbyPlace | None:
    """Interpret ``[name, None, [[mode_id, "N min"]]]`` as a nearby place."""
    mode_id = pluck(node, 2, 0, 0)
    duration_text = pluck(node, 2, 0, 1)
    if not (
        len(node) >= 3  # noqa: PLR2004 - [name, None, mode-block]
        and isinstance(node[0], str)
        and node[1] is None
        and is_int(mode_id)
        and isinstance(duration_text, str)
    ):
        return None
    match = _LEADING_INT_RE.match(duration_text)
    return NearbyPlace(
        name=node[0],
        travel_mode=_TRAVEL_MODES.get(mode_id, f"mode_{mode_id}"),
        duration_minutes=int(match.group(1)) if match else None,
        distance_text=duration_text,
    )


def _entry_metadata(entry: list[Any]) -> _EntryMetadata:
    """Walk the [2] subtree for category scores, check-in/out times, and nearby places."""
    categories: list[CategoryScore] = []
    check_in_time: str | None = None
    check_out_time: str | None = None
    nearby: list[NearbyPlace] = []

    def visit(node: object) -> None:
        nonlocal check_in_time, check_out_time
        if isinstance(node, dict):
            for child in node.values():
                visit(child)
            return
        if not isinstance(node, list):
            return
        if not categories and _is_category_block(node):
            categories.extend(_category_scores(node))
            return
        if check_in_time is None and _is_time_pair(node):
            check_in_time, check_out_time = node
            return
        if (place := _nearby_place(node)) is not None:
            nearby.append(place)
            return
        for child in node:
            visit(child)

    visit(pluck(entry, 2))
    return _EntryMetadata(
        categories=categories,
        check_in_time=check_in_time,
        check_out_time=check_out_time,
        nearby=tuple(nearby[:_MAX_NEARBY]),
    )
