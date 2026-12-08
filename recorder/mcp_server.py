"""MCP server over the live fleet, served at ``/mcp`` (streamable HTTP). Needs an API key."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .api import MAX_LIMIT
from .apikeys import KeyStore, RateLimiter, key_from_headers
from .config import SettingsStore
from .feeds import STALE_AFTER_S
from .query import CityUnavailable, UnknownCity, VehicleFilter, live_city, query_routes, query_vehicles

if TYPE_CHECKING:
    from .web import CityComponents

DEFAULT_LIMIT = 100  # keeps an agent's context from being flooded

INSTRUCTIONS = (
    "Live public transport positions in Sydney and New South Wales, from Transport for NSW. "
    "Credit the 'attribution' text when you pass the data on."
)


def _refuse_blank(**filters: str | None) -> None:
    """A blank filter matches nothing, which an agent would read as "no vehicles"."""
    for name, value in filters.items():
        if value is not None and not value.strip():
            raise ToolError(f"{name} is blank; leave it out to match anything")


def build_mcp(cities: Mapping[str, CityComponents], settings: SettingsStore) -> MCPServer:
    server = MCPServer("tfnsw-live-transport", instructions=INSTRUCTIONS)

    def city_of(city: str) -> tuple[CityComponents, tuple[str, ...]]:
        try:
            return live_city(cities, settings, city)
        except (UnknownCity, CityUnavailable) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool()
    def find_vehicles(
        city: str = "sydney",
        route: str | None = None,
        trip: str | None = None,
        vehicle: str | None = None,
        mode: str | None = None,
        max_age_s: int = STALE_AFTER_S,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Where vehicles are right now. Filters combine; leave one out to match anything.

        route: line name as passengers know it ("333", "T2", "F1", "L1", "M1") or a full route id.
        trip: trip id of one scheduled service. vehicle: vehicle id, fleet number or number plate.
        mode: "bus", "rail", "metro", "tram" or "ferry". max_age_s: oldest GPS report to include.

        Speed is in metres per second; times are local. Check "feeds": a feed with
        "fetched_at": null or a large "age_s" means there is no current data for it,
        not that no vehicles are running. "truncated" means more matched than "limit".
        """
        _refuse_blank(route=route, trip=trip, vehicle=vehicle, mode=mode)
        if not 1 <= max_age_s <= STALE_AFTER_S:
            raise ToolError(f"max_age_s must be between 1 and {STALE_AFTER_S}")
        if not 1 <= limit <= MAX_LIMIT:
            raise ToolError(f"limit must be between 1 and {MAX_LIMIT}")
        cc, enabled = city_of(city)
        flt = VehicleFilter(route=route, trip=trip, vehicle=vehicle, mode=mode, max_age_s=max_age_s)
        return query_vehicles(cc.city, cc.routes, cc.fleet, enabled, flt, datetime.now(tz=timezone.utc), limit)

    @server.tool()
    def list_routes(city: str = "sydney", mode: str | None = None) -> dict[str, Any]:
        """The lines that have vehicles right now, with how many each has.

        mode: "bus", "rail", "metro", "tram" or "ferry". Check "feeds": a feed with
        "fetched_at": null means there is no current data for it.
        """
        _refuse_blank(mode=mode)
        cc, enabled = city_of(city)
        return query_routes(cc.city, cc.routes, cc.fleet, enabled, datetime.now(tz=timezone.utc), mode)

    return server


class ApiKeyGate:
    """ASGI app that lets a request through to *app* only with a valid key within its rate limit."""

    def __init__(self, app: ASGIApp, keys: KeyStore, limiter: RateLimiter) -> None:
        self._app = app
        self._keys = keys
        self._limiter = limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            key = key_from_headers(Headers(scope=scope))
            name = self._keys.verify(key) if key else None
            if name is None:
                refusal = JSONResponse({"detail": "A valid API key is required"}, 401, {"WWW-Authenticate": "Bearer"})
                return await refusal(scope, receive, send)
            wait = self._limiter.hit(name)
            if wait is not None:
                refusal = JSONResponse({"detail": "Too many requests"}, 429, {"Retry-After": str(wait)})
                return await refusal(scope, receive, send)
        await self._app(scope, receive, send)
