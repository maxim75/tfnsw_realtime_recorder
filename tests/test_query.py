from datetime import datetime, timedelta, timezone

import pytest

from recorder.cities import load_cities
from recorder.config import SettingsStore
from recorder.fleet import Fleet
from recorder.gtfsrt import Position
from recorder.query import CityUnavailable, UnknownCity, VehicleFilter, live_city, query_routes, query_vehicles
from recorder.routes import RouteInfo

from repo_env import REPO_ENV

NOW = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
CITY = load_cities(env=REPO_ENV)["sydney"]
ENABLED = ("buses", "sydneytrains", "metro")


def pos(vid, route, age=10, trip="t1", **kw):
    return Position(vehicle_id=vid, trip_id=trip, route_id=route, latitude=-33.8, longitude=151.2,
                    bearing=None, speed=None, timestamp=NOW - timedelta(seconds=age), **kw)


@pytest.fixture
def routes(tmp_path):
    return RouteInfo(CITY, tmp_path)  # no cache: names come from the route_label pattern


@pytest.fixture
def fleet():
    f = Fleet()
    f.publish("buses", NOW, [
        pos("a", "2510_333", license_plate="MO1300", vehicle_label="13001"),
        pos("b", "2441_333", trip="t2"),
        pos("old", "2510_380", age=400),
    ])
    f.publish("sydneytrains", NOW, [pos("nt", None, trip="NonTimetabled.1")])
    return f


@pytest.fixture
def find(routes, fleet):
    def find(enabled=ENABLED, **kw):
        response = query_vehicles(CITY, routes, fleet, enabled, VehicleFilter(**kw), NOW)
        return sorted(v["vehicle_id"] for v in response["vehicles"])

    return find


def test_route_matches_line_name_or_route_id(find):
    assert find(route="333") == ["a", "b"]
    assert find(route=" 2510_333 ") == ["a"]


def test_vehicle_matches_id_label_or_plate_ignoring_case(find):
    assert find(vehicle="mo1300") == find(vehicle="13001") == find(vehicle="A") == ["a"]


def test_trip_and_combined_filters(find):
    assert find(trip="t2") == ["b"]
    assert find(route="333", trip="t2") == ["b"]


def test_vehicle_without_a_route(find):
    assert find(mode="rail") == ["nt"] == find(vehicle="nt")
    assert find(route="NonTimetabled.1") == []
    assert find(route="  ") == []  # blank matches nothing, not the vehicles with no route


def test_old_reports_and_switched_off_feeds_are_left_out(find):
    assert find(route="380") == ["old"]
    assert find(route="380", max_age_s=300) == []
    assert find(route="333", enabled=("metro",)) == []


def test_response_says_how_fresh_each_feed_is(routes, fleet):
    r = query_vehicles(CITY, routes, fleet, ENABLED, VehicleFilter(route="333"),
                       NOW + timedelta(seconds=5), limit=1)
    assert (r["count"], r["total"], r["truncated"]) == (1, 2, True)
    assert r["city"] == "sydney"
    assert r["attribution"] == "Transport for NSW (CC BY 4.0)"
    assert r["generated_at"] == "2026-12-09T11:00:05+11:00"
    assert r["feeds"] == [
        {"feed": "buses", "fetched_at": "2026-12-09T11:00:00+11:00", "age_s": 5},
        {"feed": "sydneytrains", "fetched_at": "2026-12-09T11:00:00+11:00", "age_s": 5},
        {"feed": "metro", "fetched_at": None, "age_s": None},  # not polled yet: no data, not no vehicles
    ]
    assert r["vehicles"][0] == {
        "feed": "buses", "mode": "bus", "route": "333", "route_id": "2510_333", "trip_id": "t1",
        "start_date": None, "start_time": None, "direction_id": None, "vehicle_id": "a",
        "vehicle_label": "13001", "license_plate": "MO1300", "latitude": -33.8, "longitude": 151.2,
        "bearing": None, "speed": None, "timestamp": "2026-12-09T10:59:50+11:00", "age_s": 15,
        "stop_id": None, "current_status": None, "occupancy": None,
    }


def test_routes_with_vehicles_now(routes, fleet):
    assert query_routes(CITY, routes, fleet, ENABLED, NOW)["routes"] == [
        {"route": "333", "mode": "bus", "route_ids": ["2441_333", "2510_333"], "vehicles": 2},
        {"route": "380", "mode": "bus", "route_ids": ["2510_380"], "vehicles": 1},
    ]
    assert query_routes(CITY, routes, fleet, ENABLED, NOW, mode="rail")["routes"] == []


class Components:
    def __init__(self, city):
        self.city = city


def test_live_city(tmp_path):
    cities = load_cities(env={})  # no TFNSW_API_KEY: Sydney is disabled
    components = {cid: Components(c) for cid, c in cities.items()}
    settings = SettingsStore(tmp_path / "settings.json", cities)
    found, enabled = live_city(components, settings, "prague")
    assert found is components["prague"] and enabled == ("all",)
    with pytest.raises(UnknownCity, match="nowhere"):
        live_city(components, settings, "nowhere")
    with pytest.raises(CityUnavailable, match="TFNSW_API_KEY"):
        live_city(components, settings, "sydney")
