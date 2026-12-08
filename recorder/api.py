"""REST API over the live fleet, for other applications. Needs an API key."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from .apikeys import KeyStore, RateLimiter, key_from_headers
from .config import SettingsStore
from .feeds import STALE_AFTER_S
from .query import CityUnavailable, UnknownCity, VehicleFilter, live_city, query_routes, query_vehicles

if TYPE_CHECKING:
    from .web import CityComponents

MAX_LIMIT = 10_000


def build_api_router(
    cities: Mapping[str, CityComponents], settings: SettingsStore, keys: KeyStore, limiter: RateLimiter
) -> APIRouter:
    def require_key(request: Request, response: Response) -> None:
        key = key_from_headers(request.headers)
        name = keys.verify(key) if key else None
        if name is None:
            raise HTTPException(401, "A valid API key is required", headers={"WWW-Authenticate": "Bearer"})
        wait = limiter.hit(name)
        if wait is not None:
            raise HTTPException(429, "Too many requests", headers={"Retry-After": str(wait)})
        response.headers["Cache-Control"] = "no-store"

    def city_of(city: str) -> tuple[CityComponents, tuple[str, ...]]:
        try:
            return live_city(cities, settings, city)
        except UnknownCity as exc:
            raise HTTPException(404, str(exc)) from exc
        except CityUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_key)])

    @router.get("/{city}/vehicles")
    def vehicles(
        found: tuple = Depends(city_of),
        route: str | None = Query(None, min_length=1),
        trip: str | None = Query(None, min_length=1),
        vehicle: str | None = Query(None, min_length=1),
        mode: str | None = Query(None, min_length=1),
        max_age: int = Query(STALE_AFTER_S, ge=1, le=STALE_AFTER_S),
        limit: int | None = Query(None, ge=1, le=MAX_LIMIT),
    ) -> dict:
        cc, enabled = found
        flt = VehicleFilter(route=route, trip=trip, vehicle=vehicle, mode=mode, max_age_s=max_age)
        now = datetime.now(tz=timezone.utc)
        return query_vehicles(cc.city, cc.routes, cc.fleet, enabled, flt, now, limit)

    @router.get("/{city}/routes")
    def routes(found: tuple = Depends(city_of), mode: str | None = Query(None, min_length=1)) -> dict:
        cc, enabled = found
        return query_routes(cc.city, cc.routes, cc.fleet, enabled, datetime.now(tz=timezone.utc), mode)

    return router
