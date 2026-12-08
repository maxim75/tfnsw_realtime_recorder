"""Live queries over a city's `Fleet`, shared by the REST API and the MCP server."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from .cities import City
from .config import SettingsStore
from .feeds import STALE_AFTER_S
from .fleet import Fleet
from .gtfsrt import Position
from .routes import RouteInfo

if TYPE_CHECKING:
    from .web import CityComponents


class UnknownCity(Exception):
    """No city with that id is configured."""


class CityUnavailable(Exception):
    """The city is configured but not recording; the message says why."""


@dataclass(frozen=True)
class VehicleFilter:
    """What to look for; ``None`` means any. All given filters must match."""

    route: str | None = None  # line name ("333", "T2") or full route id
    trip: str | None = None
    vehicle: str | None = None  # vehicle id, label or number plate
    mode: str | None = None
    max_age_s: int = STALE_AFTER_S  # oldest GPS report to include


def live_city(
    cities: Mapping[str, CityComponents], settings: SettingsStore, city_id: str
) -> tuple[CityComponents, tuple[str, ...]]:
    """The city's components and its switched-on feeds."""
    components = cities.get(city_id)
    if components is None:
        raise UnknownCity(f"unknown city {city_id!r}")
    if components.city.disabled_reason:
        raise CityUnavailable(components.city.disabled_reason)
    return components, settings.get(city_id).feeds


def _matches(wanted: str | None, *values: str | None) -> bool:
    """Whether *wanted* names one of *values*, ignoring case and outer spaces.

    A blank filter matches nothing (not the vehicles that lack the value).
    """
    if wanted is None:
        return True
    wanted = wanted.strip().casefold()
    return bool(wanted) and any(wanted == v.casefold() for v in values if v)


def _age(now: datetime, then: datetime) -> int:
    return max(0, int((now - then).total_seconds()))


def _iso(city: City, when: datetime) -> str:
    return when.astimezone(city.timezone).isoformat(timespec="seconds")


def _current(
    city: City, routes: RouteInfo, fleet: Fleet, enabled: Sequence[str], now: datetime, max_age_s: int
) -> Iterator[tuple[str, Position, str, str, int]]:
    """``(feed, position, line name, mode, age)`` of every recent vehicle in the enabled feeds."""
    snapshots = fleet.snapshots()
    for feed_id in enabled:
        snapshot = snapshots.get(feed_id)
        if snapshot is None:
            continue
        feed = city.feed(feed_id)
        for p in snapshot.positions:
            age = _age(now, p.timestamp)
            if age <= max_age_s:
                yield feed_id, p, routes.label(p.route_id), routes.mode(feed, p.route_id), age


def _envelope(city: City, fleet: Fleet, enabled: Sequence[str], now: datetime) -> dict:
    """Fields of every answer. ``fetched_at`` is null for a feed not yet polled successfully."""
    snapshots = fleet.snapshots()
    feeds = []
    for feed_id in enabled:
        snapshot = snapshots.get(feed_id)
        feeds.append({
            "feed": feed_id,
            "fetched_at": _iso(city, snapshot.fetched_at) if snapshot else None,
            "age_s": _age(now, snapshot.fetched_at) if snapshot else None,
        })
    return {"city": city.id, "generated_at": _iso(city, now), "attribution": city.attribution, "feeds": feeds}


def query_vehicles(
    city: City, routes: RouteInfo, fleet: Fleet, enabled: Sequence[str], flt: VehicleFilter,
    now: datetime, limit: int | None = None,
) -> dict:
    """Vehicles matching *flt*, at most *limit* of them."""
    found = []
    for feed_id, p, label, mode, age in _current(city, routes, fleet, enabled, now, flt.max_age_s):
        if not (
            _matches(flt.route, label, p.route_id)
            and _matches(flt.trip, p.trip_id)
            and _matches(flt.vehicle, p.vehicle_id, p.vehicle_label, p.license_plate)
            and _matches(flt.mode, mode)
        ):
            continue
        found.append({
            "feed": feed_id,
            "mode": mode,
            "route": label or None,
            "route_id": p.route_id,
            "trip_id": p.trip_id,
            "start_date": p.start_date,
            "start_time": p.start_time,
            "direction_id": p.direction_id,
            "vehicle_id": p.vehicle_id,
            "vehicle_label": p.vehicle_label,
            "license_plate": p.license_plate,
            "latitude": round(p.latitude, 5),
            "longitude": round(p.longitude, 5),
            "bearing": None if p.bearing is None else round(p.bearing, 1),
            "speed": None if p.speed is None else round(p.speed, 1),  # m/s
            "timestamp": _iso(city, p.timestamp),
            "age_s": age,
            "stop_id": p.stop_id,
            "current_status": p.current_status,
            "occupancy": p.occupancy,
        })
    found.sort(key=lambda v: (v["route"] or "", v["trip_id"] or "", v["vehicle_id"] or ""))
    shown = found if limit is None else found[:limit]
    return {
        **_envelope(city, fleet, enabled, now),
        "count": len(shown),
        "total": len(found),
        "truncated": len(shown) < len(found),
        "vehicles": shown,
    }


def query_routes(
    city: City, routes: RouteInfo, fleet: Fleet, enabled: Sequence[str], now: datetime, mode: str | None = None
) -> dict:
    """The lines that have vehicles now."""
    lines: dict[tuple[str, str], list[str]] = {}  # (mode, line name) -> route id per vehicle
    for _, p, label, line_mode, _age_s in _current(city, routes, fleet, enabled, now, STALE_AFTER_S):
        if p.route_id and _matches(mode, line_mode):
            lines.setdefault((line_mode, label), []).append(p.route_id)
    return {
        **_envelope(city, fleet, enabled, now),
        "routes": [
            {"route": label, "mode": line_mode, "route_ids": sorted(set(ids)), "vehicles": len(ids)}
            for (line_mode, label), ids in sorted(lines.items())
        ],
    }
