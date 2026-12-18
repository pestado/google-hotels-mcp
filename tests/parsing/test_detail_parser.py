"""Detail-response parsing: live-captured golden plus synthetic edge cases."""

import json
from datetime import date
from pathlib import Path

import pytest

from ghotels.errors import ProtocolError
from ghotels.models.detail import CancellationKind
from ghotels.parsing import parse_detail_response
from ghotels.parsing.detail import _parse_price_label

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
        assert golden["website_url"].startswith("https://www.mandarinoriental.com/")
        assert golden["description"]
        rooms = golden["rooms"]
        assert len(rooms) == 26
        assert rooms[0]["name"] == "King Room with River View"
        assert rooms[0]["max_occupancy"] == 3
        assert rooms[0]["rates"][0]["provider"] == "Booking.com"
        assert rooms[0]["rates"][0]["price"] == 1084
        assert rooms[0]["rates"][0]["total_price"] == 3252
        assert [r["rates"][0]["price"] for r in rooms] == sorted(
            r["rates"][0]["price"] for r in rooms
        )
        providers = {rate["provider"] for room in rooms for rate in room["rates"]}
        assert providers == {"Booking.com", "Expedia.co.uk", "Hotels.com", "Mandarinoriental.com"}
        assert len(golden["summary_offers"]) == 22
        assert golden["summary_offers"][0]["provider"] == "Evendo"
        assert golden["summary_offers"][0]["price"] == 940
        assert golden["summary_offers"][0]["total_price"] == 2819
        official = [o for o in golden["summary_offers"] if o["is_official"]]
        assert [o["provider"] for o in official] == ["Mandarinoriental.com"]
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
        ["Booking.com", 184, "/aclk?provider"],
        [
            [
                "King Room",
                None,
                [
                    [
                        "/aclk?rate-180",
                        [2],
                        [True, "Sep 8", "11:59 PM"],
                        None,
                        [None, None, None, None, 180],
                    ],
                    ["/aclk?deeplink", [2], [False], None, [None, None, None, None, 150]],
                ],
            ],
        ],
    ]
    entry[6] = [None, None, [None, None, [provider]]]
    return entry


class TestSyntheticDetail:
    def test_preserves_distinct_cancellation_plans_cheapest_first(self):
        detail = parse_detail_response([make_detail_entry()], reference=REFERENCE)
        (room,) = detail.rooms
        assert room.name == "King Room"
        non_ref, refundable = room.rates
        assert non_ref.price == 150
        assert non_ref.cancellation.kind is CancellationKind.NON_REFUNDABLE
        assert non_ref.booking_url == "https://www.google.com/aclk?deeplink"
        assert refundable.price == 180
        assert refundable.cancellation.kind is CancellationKind.FREE_UNTIL
        assert refundable.booking_url == "https://www.google.com/aclk?rate-180"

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


class TestRoomsAndPriceFloor:
    def test_sub_20_hostel_rates_and_room_details_preserved(self):
        entry = make_detail_entry()
        providers = [
            [
                ["Booking.com", 184, "/aclk?provider-booking"],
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
        ]
        entry[6] = [None, None, [None, None, providers]]

        detail = parse_detail_response([entry], requested_currency="EUR", reference=REFERENCE)
        assert [room.name for room in detail.rooms] == [
            "Bed in 6-Bed Mixed Dormitory (Shared Bathroom)",
            "Private Double Room (En-Suite Bathroom)",
        ]
        dorm, private = detail.rooms
        assert dorm.max_occupancy == 1
        assert dorm.rates[0].price == 14
        assert dorm.rates[0].total_price == 28
        assert dorm.rates[0].breakfast_included is True
        assert dorm.rates[0].booking_url == "https://www.google.com/aclk?dorm-rate"
        assert private.max_occupancy == 2
        assert private.rates[0].price == 65
        assert private.rates[0].booking_url is None

    def test_missing_room_blocks_or_blank_room_names_skipped(self):
        entry = make_detail_entry()
        providers = [
            [["Booking.com", 184, "/aclk?header-only"]],
            [
                ["Expedia", 89, "/aclk?expedia"],
                [
                    [
                        "   ",
                        None,
                        [["/aclk?blank", [2], [False], None, [None, None, None, None, 95]]],
                    ]
                ],
            ],
        ]
        entry[6] = [None, None, [None, None, providers]]
        assert parse_detail_response([entry], reference=REFERENCE).rooms == ()


class TestSummaryOffersAndHelpers:
    @pytest.mark.parametrize(
        ("slot", "expected"),
        [
            (["US$940"], 940),
            (["US$1,146"], 1146),
            (["€1.146"], 1146),
            (["1.146 €"], 1146),
            (["1 146 €"], 1146),
            (["£1,200,000"], 1200000),
            (["¥12800"], 12800),
            (["$0"], None),
            (["free"], None),
            (["12.3456"], None),
            (["1,234.567"], None),
            (["10-20"], None),
            ([], None),
            (None, None),
        ],
    )
    def test_parse_price_label(self, slot, expected):
        assert _parse_price_label(slot) == expected

    def test_parses_organic_providers_and_rate_helpers(self):
        entry = make_detail_entry()
        organic = [
            [
                ["Direct.com", 1, "/travel/lodging/clk?a=1", None, None, True],
                *([None] * 11),
                [
                    None,
                    None,
                    None,
                    None,
                    ["€1.146"],
                    ["€3.438"],
                    *([None] * 6),
                    [None, [True, "Sep 9"]],
                ],
            ],
            [
                ["CheapOTA", 2, "/travel/lodging/clk?a=2", None, None, False],
                *([None] * 11),
                [None, None, None, None, ["€145"], ["€435"], *([None] * 6), [None, [False]]],
            ],
        ]
        block = [None] * 22
        block[2] = entry[6][2][2]
        block[21] = organic
        entry[6][2] = block

        detail = parse_detail_response([entry], requested_currency="EUR", reference=REFERENCE)
        assert [o.provider for o in detail.summary_offers] == ["CheapOTA", "Direct.com"]
        assert detail.summary_offers[0].price == 145
        assert detail.summary_offers[1].price == 1146
        assert detail.summary_offers[1].is_official is True
        assert detail.cheapest_rate is not None
        assert detail.cheapest_rate.price == 150
        assert detail.cheapest_refundable_rate is not None
        assert detail.cheapest_refundable_rate.price == 180
