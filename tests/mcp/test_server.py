"""MCP server tests via an in-process FastMCP client (no network)."""

import json

import pytest
from fastmcp import Client
from pydantic import ValidationError

from ghotels.api import AsyncGoogleHotels
from ghotels.mcp import runtime
from ghotels.mcp.config import McpSettings
from ghotels.mcp.server import mcp
from ghotels.models import Currency, SortBy

DATE_ARGS = {"check_in": "2026-09-10", "check_out": "2026-09-13"}


@pytest.fixture(autouse=True)
def scripted_api(fixture_transport):
    runtime.set_api(AsyncGoogleHotels(fixture_transport))
    yield
    runtime.set_api(None)


def tool_payload(result):
    return json.loads(result.content[0].text)


class TestSurface:
    async def test_three_tools_two_prompts_one_resource(self):
        async with Client(mcp) as client:
            tools = {t.name for t in await client.list_tools()}
            prompts = {p.name for p in await client.list_prompts()}
            resources = [str(r.uri) for r in await client.list_resources()]
        assert tools == {"search_hotels", "get_hotel_details", "search_hotels_with_details"}
        assert prompts == {"choosing-a-tool", "compare-hotels-in-city"}
        assert resources == ["resource://google-hotels-mcp/configuration"]

    async def test_configuration_resource_payload(self):
        async with Client(mcp) as client:
            content = await client.read_resource("resource://google-hotels-mcp/configuration")
        payload = json.loads(content[0].text)
        assert payload["environment"]["prefix"] == "GHOTELS_MCP_"
        assert "GHOTELS_RPS" in payload["environment"]["variables"]
        assert payload["hard_max_hotels"] == 15


class TestSearchHotels:
    async def test_success_envelope(self):
        async with Client(mcp) as client:
            result = await client.call_tool("search_hotels", {"query": "new york hotels"})
        envelope = tool_payload(result)
        assert envelope["ok"] is True
        assert envelope["kind"] == "search"
        assert envelope["count"] == 20
        assert envelope["results"][0]["entity_key"]

    async def test_case_insensitive_enums(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "search_hotels",
                {
                    "query": "new york hotels",
                    "amenities": ["pool", "Wifi"],
                    "brands": ["hilton"],
                    "sort_by": "lowest_price",
                    "currency": "usd",
                },
            )
        envelope = tool_payload(result)
        assert envelope["ok"] is True
        assert envelope["query"]["amenities"] == ["POOL", "WIFI"]

    async def test_unknown_amenity_is_helpful_error(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "search_hotels", {"query": "x", "amenities": ["JACUZZI"]}
            )
        envelope = tool_payload(result)
        assert envelope["ok"] is False
        assert "JACUZZI" in envelope["error"]["message"]
        assert "POOL" in envelope["error"]["message"]

    async def test_children_ages_mismatch_is_error(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "search_hotels", {"query": "x", "children": 2, "child_ages": [7]}
            )
        envelope = tool_payload(result)
        assert envelope["ok"] is False
        assert "one age" in envelope["error"]["message"]

    async def test_max_results_caps(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "search_hotels", {"query": "new york hotels", "max_results": 4}
            )
        assert tool_payload(result)["count"] == 4


class TestGetHotelDetails:
    async def test_success_with_occupancy(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_hotel_details",
                {"entity_key": "ChkX", **DATE_ARGS, "adults": 3, "children": 1, "child_ages": [7]},
            )
        envelope = tool_payload(result)
        assert envelope["ok"] is True
        assert envelope["query"]["guests"]["adults"] == 3
        (record,) = envelope["results"]
        assert record["rooms"][0]["rates"][0]["currency"] == "USD"

    async def test_bad_date_is_error_envelope(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_hotel_details",
                {"entity_key": "ChkX", "check_in": "soon", "check_out": "2026-09-13"},
            )
        envelope = tool_payload(result)
        assert envelope["ok"] is False
        assert "YYYY-MM-DD" in envelope["error"]["message"]


class TestSearchWithDetails:
    async def test_enrich_envelope(self):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "search_hotels_with_details",
                {"query": "new york hotels", **DATE_ARGS, "max_hotels": 2},
            )
        envelope = tool_payload(result)
        assert envelope["ok"] is True
        assert envelope["kind"] == "enrich"
        assert envelope["count"] == 2
        assert all(item["ok"] and item["detail"] for item in envelope["results"])


class TestPrompts:
    async def test_choosing_a_tool(self):
        async with Client(mcp) as client:
            result = await client.get_prompt("choosing-a-tool", {"user_intent": "compare rates"})
        text = result.messages[0].content.text
        assert "search_hotels_with_details" in text
        assert "compare rates" in text

    async def test_compare_hotels_caps_max(self):
        async with Client(mcp) as client:
            result = await client.get_prompt(
                "compare-hotels-in-city",
                {
                    "city": "Paris",
                    "check_in": "2026-09-10",
                    "check_out": "2026-09-13",
                    "max_hotels": 99,
                },
            )
        assert "max_hotels=15" in result.messages[0].content.text


class TestSchemaAndConfig:
    async def test_search_with_details_exposes_parameter_descriptions(self):
        async with Client(mcp) as client:
            tools = {t.name: t for t in await client.list_tools()}
        props = tools["search_hotels_with_details"].inputSchema["properties"]
        for param in ("adults", "currency", "sort_by", "amenities", "brands", "free_cancellation"):
            assert props[param].get("description"), f"missing description for {param}"

    def test_mcp_settings_validates_and_normalizes_enums(self, monkeypatch):
        monkeypatch.setenv("GHOTELS_MCP_DEFAULT_CURRENCY", "eur")
        monkeypatch.setenv("GHOTELS_MCP_DEFAULT_SORT_BY", "lowest-price")
        cfg = McpSettings()
        assert cfg.default_currency is Currency.EUR
        assert cfg.default_sort_by is SortBy.LOWEST_PRICE

        monkeypatch.setenv("GHOTELS_MCP_DEFAULT_CURRENCY", "NOT_A_CURRENCY")
        with pytest.raises(ValidationError):
            McpSettings()

    async def test_runtime_aclose_only_closes_owned_client(self, fixture_transport):
        closed = []

        async def track_close():
            closed.append(True)

        fixture_transport.aclose = track_close
        injected = AsyncGoogleHotels(fixture_transport)
        runtime.set_api(injected)
        await runtime.aclose_api()
        assert not closed
        assert runtime.get_api() is injected
