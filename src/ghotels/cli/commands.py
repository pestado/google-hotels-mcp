"""CLI subcommands: search, details, enrich, mcp, mcp-http, setup."""

from __future__ import annotations

import json
from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any, NoReturn

import typer

from ghotels.api import HARD_MAX_HOTELS
from ghotels.cli import runtime
from ghotels.cli.render import (
    console,
    emit_json,
    emit_jsonl,
    render_detail,
    render_enriched,
    render_search_table,
)
from ghotels.envelope import detail_query, dump_enriched, dump_model, error_envelope
from ghotels.errors import GHotelsError
from ghotels.models import (
    Amenity,
    Brand,
    Currency,
    Guests,
    Location,
    MinRating,
    PropertyType,
    SearchFilters,
    SortBy,
    StayDates,
)

if TYPE_CHECKING:
    from collections.abc import Callable


class OutputFormat(str, Enum):
    """How a command prints its results."""

    TEXT = "text"
    JSON = "json"
    JSONL = "jsonl"


class SetupClient(str, Enum):
    """MCP clients ``ghotels setup`` can register with."""

    CLAUDE = "claude"
    CODEX = "codex"
    CHATGPT = "chatgpt"


QueryArg = Annotated[str, typer.Argument(help='Search text, e.g. "tokyo hotels".')]
FormatOption = Annotated[
    OutputFormat, typer.Option("--format", "-f", help="Output format.", case_sensitive=False)
]
CheckInOption = Annotated[str | None, typer.Option("--check-in", help="Check-in (YYYY-MM-DD).")]
CheckOutOption = Annotated[str | None, typer.Option("--check-out", help="Check-out (YYYY-MM-DD).")]
AdultsOption = Annotated[int, typer.Option("--adults", min=1, max=12, help="Adults travelling.")]
ChildAgeOption = Annotated[
    list[int] | None, typer.Option("--child-age", min=0, max=17, help="One age per child.")
]
CurrencyOption = Annotated[
    Currency, typer.Option("--currency", case_sensitive=False, help="ISO 4217 currency.")
]
PropertyTypeOption = Annotated[PropertyType, typer.Option("--property-type", case_sensitive=False)]
SortByOption = Annotated[SortBy, typer.Option("--sort-by", case_sensitive=False)]
StarsOption = Annotated[
    list[int] | None, typer.Option("--stars", min=1, max=5, help="Star class; repeat for several.")
]
MinRatingOption = Annotated[MinRating | None, typer.Option("--min-rating", case_sensitive=False)]
AmenityOption = Annotated[
    list[Amenity] | None, typer.Option("--amenity", case_sensitive=False, help="Repeat.")
]
BrandOption = Annotated[
    list[Brand] | None, typer.Option("--brand", case_sensitive=False, help="Repeat.")
]
PriceMinOption = Annotated[int | None, typer.Option("--price-min", min=0)]
PriceMaxOption = Annotated[int | None, typer.Option("--price-max", min=0)]
FreeCancellationOption = Annotated[bool, typer.Option("--free-cancellation")]
EcoCertifiedOption = Annotated[bool, typer.Option("--eco-certified")]
SpecialOffersOption = Annotated[bool, typer.Option("--special-offers")]


def _emit(
    output: OutputFormat,
    *,
    kind: str,
    query: dict[str, Any],
    records: list[dict[str, Any]],
    render_text: Callable[[], None],
) -> None:
    if output is OutputFormat.JSON:
        emit_json(kind, query, records)
    elif output is OutputFormat.JSONL:
        emit_jsonl(records)
    else:
        render_text()


def _fail(kind: str, error: Exception, output: OutputFormat) -> NoReturn:
    envelope = error_envelope(kind, error)
    if output is OutputFormat.TEXT:
        message = envelope["error"]["message"]
        retry = " (retryable — try again shortly)" if envelope["error"]["retryable"] else ""
        console.print(f"[red]error:[/red] {message}{retry}", highlight=False)
    else:
        console.file.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    raise typer.Exit(1)


def _build_filters(
    query: str,
    *,
    check_in: str | None,
    check_out: str | None,
    require_dates: bool = False,
    adults: int,
    child_ages: list[int] | None,
    currency: Currency,
    property_type: PropertyType,
    sort_by: SortBy,
    stars: list[int] | None,
    min_rating: MinRating | None,
    amenities: list[Amenity] | None,
    brands: list[Brand] | None,
    price_min: int | None,
    price_max: int | None,
    free_cancellation: bool,
    eco_certified: bool,
    special_offers: bool,
) -> SearchFilters:
    try:
        dates = (
            StayDates.require_pair(check_in, check_out)
            if require_dates
            else StayDates.from_pair(check_in, check_out)
        )
        return SearchFilters(
            location=Location(query=query),
            dates=dates,
            guests=Guests(adults=adults, child_ages=child_ages or []),
            currency=currency,
            property_type=property_type,
            sort_by=sort_by,
            star_classes=stars or [],
            min_rating=min_rating,
            amenities=amenities or [],
            brands=brands or [],
            price_min=price_min,
            price_max=price_max,
            free_cancellation=free_cancellation,
            eco_certified=eco_certified,
            special_offers=special_offers,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


def search(
    query: QueryArg,
    check_in: CheckInOption = None,
    check_out: CheckOutOption = None,
    adults: AdultsOption = 2,
    child_age: ChildAgeOption = None,
    currency: CurrencyOption = Currency.USD,
    property_type: PropertyTypeOption = PropertyType.HOTELS,
    sort_by: SortByOption = SortBy.RELEVANCE,
    stars: StarsOption = None,
    min_rating: MinRatingOption = None,
    amenity: AmenityOption = None,
    brand: BrandOption = None,
    price_min: PriceMinOption = None,
    price_max: PriceMaxOption = None,
    free_cancellation: FreeCancellationOption = False,
    eco_certified: EcoCertifiedOption = False,
    special_offers: SpecialOffersOption = False,
    max_results: Annotated[
        int | None, typer.Option("--max-results", min=1, max=25, help="Cap the result list.")
    ] = None,
    output: FormatOption = OutputFormat.TEXT,
) -> None:
    """Search hotels: filters in, a ranked list with prices and ratings out."""
    filters = _build_filters(
        query,
        check_in=check_in,
        check_out=check_out,
        adults=adults,
        child_ages=child_age,
        currency=currency,
        property_type=property_type,
        sort_by=sort_by,
        stars=stars,
        min_rating=min_rating,
        amenities=amenity,
        brands=brand,
        price_min=price_min,
        price_max=price_max,
        free_cancellation=free_cancellation,
        eco_certified=eco_certified,
        special_offers=special_offers,
    )
    try:
        with runtime.make_client() as client:
            hotels = client.search(filters)
    except GHotelsError as exc:
        _fail("search", exc, output)

    if max_results is not None:
        hotels = hotels[:max_results]
    _emit(
        output,
        kind="search",
        query=filters.model_dump(mode="json"),
        records=[dump_model(h) for h in hotels],
        render_text=lambda: render_search_table(hotels, title=query),
    )


def details(
    entity_key: Annotated[str, typer.Argument(help="Hotel identifier from a prior search result.")],
    check_in: CheckInOption = None,
    check_out: CheckOutOption = None,
    adults: AdultsOption = 2,
    child_age: ChildAgeOption = None,
    currency: CurrencyOption = Currency.USD,
    output: FormatOption = OutputFormat.TEXT,
) -> None:
    """Fetch one hotel's rooms, per-provider rates, and cancellation policies."""
    try:
        dates = StayDates.require_pair(check_in, check_out)
        guests = Guests(adults=adults, child_ages=child_age or [])
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    try:
        with runtime.make_client() as client:
            detail = client.details(entity_key, dates=dates, guests=guests, currency=currency)
    except GHotelsError as exc:
        _fail("detail", exc, output)

    _emit(
        output,
        kind="detail",
        query=detail_query(entity_key, dates=dates, guests=guests, currency=currency),
        records=[dump_model(detail)],
        render_text=lambda: render_detail(detail),
    )


def enrich(
    query: QueryArg,
    check_in: CheckInOption = None,
    check_out: CheckOutOption = None,
    adults: AdultsOption = 2,
    child_age: ChildAgeOption = None,
    currency: CurrencyOption = Currency.USD,
    property_type: PropertyTypeOption = PropertyType.HOTELS,
    sort_by: SortByOption = SortBy.RELEVANCE,
    stars: StarsOption = None,
    min_rating: MinRatingOption = None,
    amenity: AmenityOption = None,
    brand: BrandOption = None,
    price_min: PriceMinOption = None,
    price_max: PriceMaxOption = None,
    free_cancellation: FreeCancellationOption = False,
    eco_certified: EcoCertifiedOption = False,
    special_offers: SpecialOffersOption = False,
    max_hotels: Annotated[
        int, typer.Option("--max-hotels", min=1, max=HARD_MAX_HOTELS, help="Hotels to enrich.")
    ] = 5,
    output: FormatOption = OutputFormat.TEXT,
) -> None:
    """Search, then fetch rooms/rates for the top hotels in parallel."""
    filters = _build_filters(
        query,
        check_in=check_in,
        check_out=check_out,
        require_dates=True,
        adults=adults,
        child_ages=child_age,
        currency=currency,
        property_type=property_type,
        sort_by=sort_by,
        stars=stars,
        min_rating=min_rating,
        amenities=amenity,
        brands=brand,
        price_min=price_min,
        price_max=price_max,
        free_cancellation=free_cancellation,
        eco_certified=eco_certified,
        special_offers=special_offers,
    )
    try:
        with runtime.make_client() as client:
            items = client.search_with_details(filters, max_hotels=max_hotels)
    except GHotelsError as exc:
        _fail("enrich", exc, output)

    _emit(
        output,
        kind="enrich",
        query=filters.model_dump(mode="json"),
        records=[dump_enriched(item) for item in items],
        render_text=lambda: render_enriched(items),
    )


def mcp() -> None:
    """Run the MCP server on stdio (what Claude Code / Desktop / Codex spawn)."""
    from ghotels.mcp.server import run  # noqa: PLC0415 - defer FastMCP import to server startup

    run()


def mcp_http(
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 8000,
) -> None:
    """Run the MCP server over streamable HTTP (dev / Docker)."""
    from ghotels.mcp.server import run_http  # noqa: PLC0415 - defer FastMCP import

    run_http(host=host, port=port)


def setup(
    client: Annotated[SetupClient, typer.Argument(help="Which MCP client to register with.")],
    print_only: Annotated[
        bool, typer.Option("--print-only", help="Print the config instead of registering.")
    ] = False,
) -> None:
    """Register the ghotels MCP server with Claude, Codex, or ChatGPT."""
    from ghotels.mcp.setup import chatgpt, claude, codex  # noqa: PLC0415 - defer heavy imports

    backend = {
        SetupClient.CLAUDE: claude.register,
        SetupClient.CODEX: codex.register,
        SetupClient.CHATGPT: chatgpt.register,
    }[client]
    console.print(backend(print_only=print_only), highlight=False)
