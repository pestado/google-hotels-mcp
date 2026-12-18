"""Detail-response parsing: live-captured golden plus synthetic edge cases."""

import json
from datetime import date
from pathlib import Path

import pytest

from ghotels.errors import ProtocolError
from ghotels.models.detail import CancellationKind
from ghotels.parsing import parse_detail_response

FIXTURES = Path(__file__).parent.parent / "fixtures"

REFERENCE = date(2026, 9, 10)


def normalize(detail):
    data = detail.model_dump(mode="json")
    data["amenities"] = sorted(data["amenities"])
    return data


class TestGolden:
    """Pin the full parse of a live-captured detail response."""

    def test_parse_is_stable(self):
        inner = json.loads((FIXTURES / "detail_response.json").read_text())
        golden = json.loads((FIXTURES / "detail_parsed_golden.json").read_text())
        parsed = parse_detail_response(inner, requested_currency="USD", reference=REFERENCE)
        assert normalize(parsed) == golden

    def test_golden_sanity(self):
        golden = json.loads((FIXTURES / "detail_parsed_golden.json").read_text())
        assert golden["name"] == "Mandarin Oriental, New York"
        assert golden["address"].startswith("80 Columbus Cir")
        assert golden["phone"].startswith("+1")
        assert golden["description"]

        rooms = golden["rooms"]
        assert len(rooms) == 26
        assert all(room["name"] != "Standard Room" for room in rooms)
        assert rooms[0]["name"] == "King Room with River View"
        assert rooms[0]["max_occupancy"] == 3
        assert rooms[0]["rates"][0]["provider"] == "Booking.com"
        assert rooms[0]["rates"][0]["price"] == 1084
        assert rooms[0]["rates"][0]["total_price"] == 3252

        # Rooms are sorted by their cheapest rate; rates within each room are sorted cheapest first.
        room_min_prices = [room["rates"][0]["price"] for room in rooms]
        assert room_min_prices == sorted(room_min_prices)
        for room in rooms:
            prices = [rate["price"] for rate in room["rates"]]
            assert prices == sorted(prices)
            assert all(rate["currency"] == "USD" for rate in room["rates"])
            assert all(rate["includes_taxes_and_fees"] is False for rate in room["rates"])
            deadlines = [rate["cancellation"]["free_until"] for rate in room["rates"]]
            assert all(d and d.startswith("2026-09-0") for d in deadlines)

        providers = {rate["provider"] for room in rooms for rate in room["rates"]}
        assert providers == {"Booking.com", "Expedia.co.uk", "Hotels.com", "Mandarinoriental.com"}
        assert len(golden["reviews"]) == 2
        assert all(review["body"] for review in golden["reviews"])


def make_detail_entry():
    """Synthetic single-hotel detail entry with one provider."""
    entry = [None] * 48
    entry[1] = "Detail Hotel"
    entry[2] = [[40.7, -74.0], [[["1 Test St, Test City"]]], ["+1 555-0100"]]
    entry[9] = "0x1:0x2"
    entry[11] = ["A lovely test property."]
    entry[20] = "ChkI-detail"
    provider = [
        ["Booking.com", None, "/aclk?deeplink"],
        [
            [
                "King Room",
                None,
                [
                    [None, None, [True, "Sep 8", "11:59 PM"], None, [None, None, None, None, 180]],
                    [None, None, [False], None, [None, None, None, None, 150]],
                ],
            ],
        ],
    ]
    entry[6] = [None, None, [None, None, [provider]]]
    return entry


class TestSyntheticDetail:
    def test_cheapest_rate_and_its_own_cancellation_win(self):
        detail = parse_detail_response([make_detail_entry()], reference=REFERENCE)
        (room,) = detail.rooms
        assert room.name == "King Room"
        (rate,) = room.rates
        assert rate.price == 150
        assert rate.cancellation.kind is CancellationKind.NON_REFUNDABLE
        assert rate.booking_url == "https://www.google.com/aclk?deeplink"

    def test_requested_currency_propagates_to_rates(self):
        """Detail responses carry no currency — the request context must (fix PR #5)."""
        detail = parse_detail_response(
            [make_detail_entry()], requested_currency="EUR", reference=REFERENCE
        )
        assert detail.rooms[0].rates[0].currency == "EUR"

    def test_currency_defaults_to_usd(self):
        detail = parse_detail_response([make_detail_entry()], reference=REFERENCE)
        assert detail.rooms[0].rates[0].currency == "USD"

    def test_address_phone_description(self):
        detail = parse_detail_response([make_detail_entry()], reference=REFERENCE)
        assert detail.address == "1 Test St, Test City"
        assert detail.phone == "+1 555-0100"
        assert detail.description == "A lovely test property."

    def test_no_entry_raises_protocol_error(self):
        with pytest.raises(ProtocolError, match="no hotel entry"):
            parse_detail_response([["not", "a", "hotel"]])


class TestRoomsAndPriceFloor:
    def test_sub_20_hostel_rates_and_room_details_preserved(self):
        """Dedicated rate slots accept sub-20 nightly rates and extract metadata."""
        entry = make_detail_entry()
        providers = [
            [
                ["Booking.com", None, "/aclk?provider-booking"],
                [
                    [
                        "Bed in 6-Bed Mixed Dormitory (Shared Bathroom)",
                        None,
                        [
                            [
                                "/aclk?dorm-rate",
                                [1],
                                [False],
                                None,
                                [None, None, None, None, 14],
                                [None, None, None, None, 28],
                                None,
                                True,
                            ],
                            # Non-price/invalid values (0, bool) must be ignored.
                            [None, [1], [False], None, [None, None, None, None, 0]],
                            [None, [1], [False], None, [None, None, None, None, True]],
                        ],
                    ],
                    [
                        "Private Double Room (En-Suite Bathroom)",
                        None,
                        [
                            [
                                None,
                                [2],
                                [True, "Sep 9", "6:00 PM"],
                                None,
                                [None, None, None, None, 65],
                                [None, None, None, None, 130],
                                None,
                                None,
                            ],
                        ],
                    ],
                ],
            ],
            [
                ["Hostelworld", None, "/aclk?provider-hw"],
                [
                    [
                        "Bed in 6-Bed Mixed Dormitory (Shared Bathroom)",
                        None,
                        [
                            [
                                "/aclk?hw-dorm",
                                [1],
                                [False],
                                None,
                                [None, None, None, None, 16],
                                [None, None, None, None, 32],
                            ],
                        ],
                    ],
                ],
            ],
        ]
        entry[6] = [None, None, [None, None, providers]]

        detail = parse_detail_response([entry], requested_currency="EUR", reference=REFERENCE)
        assert [room.name for room in detail.rooms] == [
            "Bed in 6-Bed Mixed Dormitory (Shared Bathroom)",
            "Private Double Room (En-Suite Bathroom)",
        ]

        dorm, private = detail.rooms
        assert dorm.max_occupancy == 1
        assert [rate.provider for rate in dorm.rates] == ["Booking.com", "Hostelworld"]
        assert dorm.rates[0].price == 14
        assert dorm.rates[0].total_price == 28
        assert dorm.rates[0].breakfast_included is True
        assert dorm.rates[0].includes_taxes_and_fees is False
        assert dorm.rates[0].booking_url == "https://www.google.com/aclk?dorm-rate"
        assert dorm.rates[1].price == 16
        assert dorm.rates[1].total_price == 32
        assert dorm.rates[1].breakfast_included is False

        assert private.max_occupancy == 2
        assert private.rates[0].price == 65
        assert private.rates[0].total_price == 130
        assert private.rates[0].booking_url == "https://www.google.com/aclk?provider-booking"

    def test_header_fallback_uses_standard_room_and_keeps_guard(self):
        """Providers without room blocks fall back to Standard Room with >=20 guard."""
        entry = make_detail_entry()
        providers = [
            [["SummaryOTA", 5, "/aclk?summary", 95]],
            [["FlagOnlyOTA", 5, "/aclk?flag-only"]],
        ]
        entry[6] = [None, None, [None, None, providers]]

        detail = parse_detail_response([entry], reference=REFERENCE)
        (room,) = detail.rooms
        assert room.name == "Standard Room"
        (rate,) = room.rates
        assert rate.provider == "SummaryOTA"
        assert rate.price == 95
        assert rate.total_price is None


class TestAmenityLabels:
    def test_structured_labels_parsed_and_cleaned(self):
        entry = make_detail_entry()
        entry[10] = [
            [
                [None, [["<b>Free Wi-Fi</b>"], ["Pool &amp; spa"]]],
                [None, [["Free Wi-Fi"], ["  Breakfast   buffet  "]]],
            ]
        ]
        detail = parse_detail_response([entry], reference=REFERENCE)
        assert detail.amenity_labels == ("Free Wi-Fi", "Pool & spa", "Breakfast buffet")

    def test_absent_label_groups_yield_empty(self):
        """Live responses often carry no label records — never invent labels."""
        detail = parse_detail_response([make_detail_entry()], reference=REFERENCE)
        assert detail.amenity_labels == ()


class TestReviews:
    def test_segmented_body_with_author(self):
        entry = make_detail_entry()
        entry[7] = [
            None,
            None,
            None,
            [
                [
                    [["“Loved the ", False], ["pool", True], [" and the staff.”", False]],
                    ["https://avatar.example/img", 40, 40],
                    "Jane D",
                ],
            ],
        ]
        detail = parse_detail_response([entry], reference=REFERENCE)
        (review,) = detail.reviews
        assert review.body == "“Loved the pool and the staff.”"
        assert review.author == "Jane D"
        assert review.rating is None
