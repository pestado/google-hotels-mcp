"""Unit tests for typed model projection."""

import json
from datetime import date
from pathlib import Path

from ghotels.models.detail import Cancellation, CancellationKind, HotelDetail, Rate, Room
from ghotels.parsing import parse_detail_response
from ghotels.projection import ProjectionOptions, project_detail

FIXTURES = Path(__file__).parent.parent / "fixtures"


def test_project_detail_compact_caps_nearby_and_summary_offers():
    inner = json.loads((FIXTURES / "detail_response.json").read_text())
    detail = parse_detail_response(inner, requested_currency="USD", reference=date(2026, 9, 10))
    projected = project_detail(
        detail, ProjectionOptions(compact=True, max_rooms=3, max_rates_per_room=1)
    )
    assert projected.image_urls == ()
    assert len(projected.nearby) == 5
    assert projected.rating is not None
    assert projected.rating.histogram == {}
    assert len(projected.summary_offers) == 5
    assert len(projected.rooms) == 3
    assert all(len(room.rates) == 1 for room in projected.rooms)


def test_project_detail_refundable_only_drops_non_refundable_rooms_and_rates():
    detail = HotelDetail(
        name="Test",
        rooms=(
            Room(
                name="Non-Ref Only",
                rates=(
                    Rate(
                        provider="A",
                        price=100,
                        currency="USD",
                        cancellation=Cancellation(kind=CancellationKind.NON_REFUNDABLE),
                    ),
                ),
            ),
            Room(
                name="Mixed Room",
                rates=(
                    Rate(
                        provider="A",
                        price=110,
                        currency="USD",
                        cancellation=Cancellation(kind=CancellationKind.NON_REFUNDABLE),
                    ),
                    Rate(
                        provider="A",
                        price=130,
                        currency="USD",
                        cancellation=Cancellation(kind=CancellationKind.FREE_UNTIL),
                    ),
                ),
            ),
        ),
    )
    projected = project_detail(detail, ProjectionOptions(refundable_only=True))
    assert [r.name for r in projected.rooms] == ["Mixed Room"]
    assert [rate.price for rate in projected.rooms[0].rates] == [130]
