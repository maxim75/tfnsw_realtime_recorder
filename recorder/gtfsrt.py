"""Generic GTFS-Realtime vehicle position client."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

import requests
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

USER_AGENT = "tfnsw-realtime-recorder"


@dataclass
class Position:
    vehicle_id: str | None
    trip_id: str | None
    route_id: str | None
    latitude: float
    longitude: float
    bearing: float | None
    speed: float | None
    timestamp: datetime | None  # aware UTC
    # Served by the live API; not recorded. None when the feed leaves them out.
    start_date: str | None = None  # service date of the trip, YYYYMMDD
    start_time: str | None = None
    direction_id: int | None = None
    vehicle_label: str | None = None  # fleet number (buses) or trip description (trains, ferries)
    license_plate: str | None = None
    stop_id: str | None = None
    current_status: str | None = None  # e.g. STOPPED_AT
    occupancy: str | None = None  # e.g. MANY_SEATS_AVAILABLE


class FetchError(Exception):
    """A feed could not be fetched or decoded. Never contains header values."""


def _timestamp(value: int) -> datetime | None:
    """UTC time of a POSIX timestamp; None when unset or absurd (e.g. milliseconds)."""
    if not value:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _enum_name(message, field: str) -> str | None:
    """Name of an optional enum field, or None when unset (its zero value is meaningful)."""
    if not message.HasField(field):
        return None
    values = message.DESCRIPTOR.fields_by_name[field].enum_type.values_by_number
    value = values.get(getattr(message, field))
    return value.name if value else None


def _position(entity) -> Position | None:
    if not entity.HasField("vehicle"):
        return None
    vp = entity.vehicle
    if not vp.HasField("position"):
        return None
    pos = vp.position
    return Position(
        vehicle_id=vp.vehicle.id or None,
        trip_id=vp.trip.trip_id or None,
        route_id=vp.trip.route_id or None,
        latitude=pos.latitude,
        longitude=pos.longitude,
        bearing=pos.bearing if pos.HasField("bearing") else None,
        speed=pos.speed if pos.HasField("speed") else None,
        timestamp=_timestamp(vp.timestamp),
        start_date=vp.trip.start_date or None,
        start_time=vp.trip.start_time or None,
        direction_id=vp.trip.direction_id if vp.trip.HasField("direction_id") else None,
        vehicle_label=vp.vehicle.label or None,
        license_plate=vp.vehicle.license_plate or None,
        stop_id=vp.stop_id or None,
        current_status=_enum_name(vp, "current_status"),
        occupancy=_enum_name(vp, "occupancy_status"),
    )


class GtfsRtClient:
    def __init__(self, timeout: float = 8, session: requests.Session | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()

    def fetch(self, url: str, headers: Mapping[str, str]) -> list[Position]:
        sent = dict(headers)
        if not any(k.lower() == "user-agent" for k in sent):
            sent["User-Agent"] = USER_AGENT
        try:
            response = self.session.get(url, headers=sent, timeout=self.timeout)
        except requests.RequestException as e:
            raise FetchError(f"request failed: {type(e).__name__}") from None
        if not 200 <= response.status_code < 300:
            raise FetchError(f"HTTP {response.status_code}")
        feed = gtfs_realtime_pb2.FeedMessage()
        try:
            feed.ParseFromString(response.content)
        except DecodeError as e:
            raise FetchError(f"invalid GTFS-Realtime payload: {e}") from None
        return [p for p in map(_position, feed.entity) if p is not None]
