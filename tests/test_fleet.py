from datetime import datetime, timezone

from recorder.fleet import Fleet
from recorder.gtfsrt import Position

NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


def pos(vid, lat=-33.8, lon=151.2, ts=NOW, **kw):
    return Position(vehicle_id=vid, trip_id="t", route_id="2510_333", latitude=lat,
                    longitude=lon, bearing=None, speed=None, timestamp=ts, **kw)


def ids(fleet, feed="buses"):
    return [p.vehicle_id for p in fleet.snapshots()[feed].positions]


def test_publish_replaces_the_feed_snapshot():
    fleet = Fleet()
    fleet.publish("buses", NOW, [pos("a"), pos("b")])
    fleet.publish("metro", NOW, [pos("m")])
    fleet.publish("buses", NOW, [pos("b")])
    assert ids(fleet) == ["b"] and ids(fleet, "metro") == ["m"]


def test_drops_positions_without_fix_or_time():
    fleet = Fleet()
    fleet.publish("buses", NOW, [pos("a"), pos("nofix", lat=0.0, lon=0.0), pos("notime", ts=None)])
    assert ids(fleet) == ["a"]
