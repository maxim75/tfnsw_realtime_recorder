from dataclasses import replace
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from recorder.apikeys import KeyStore, RateLimiter
from recorder.gtfsrt import Position
from recorder.web import create_app

from test_web import AUTH, make_components

URL = "/api/v1/sydney/vehicles"


def publish(comps):
    now = datetime.now(tz=timezone.utc)
    comps.cities["sydney"].fleet.publish("buses", now, [
        Position("a", "t", "2510_333", -33.8, 151.2, None, None, now)])


@pytest.fixture
def api(tmp_path):
    comps = make_components(tmp_path)
    publish(comps)
    key = KeyStore(tmp_path / "api_keys.json").create("test")
    with TestClient(create_app(comps.env, comps)) as client:
        yield client, {"Authorization": f"Bearer {key}"}, key


def test_needs_an_api_key(api):
    client, bearer, key = api
    r = client.get(URL)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert client.get(URL, headers={"X-API-Key": "tfr_wrong"}).status_code == 401
    assert client.get(URL, auth=AUTH).status_code == 401
    assert client.get(URL, params={"api_key": key}).status_code == 401  # never from the URL
    assert client.get(URL, headers={"X-API-Key": key}).status_code == 200
    assert client.get("/api/status", headers=bearer).status_code == 401


def test_vehicles_and_routes(api):
    client, bearer, _ = api
    r = client.get(URL, params={"route": "333"}, headers=bearer)
    assert [v["vehicle_id"] for v in r.json()["vehicles"]] == ["a"]
    assert r.headers["cache-control"] == "no-store"
    assert client.get(URL, params={"route": "999"}, headers=bearer).json()["vehicles"] == []
    routes = client.get("/api/v1/sydney/routes", headers=bearer).json()["routes"]
    assert [x["route"] for x in routes] == ["333"]


@pytest.mark.parametrize("params", [{"route": ""}, {"max_age": 0}, {"max_age": 601}, {"limit": 0}])
def test_bad_parameters(api, params):
    client, bearer, _ = api
    assert client.get(URL, params=params, headers=bearer).status_code == 422


def test_unknown_city(api):
    client, bearer, _ = api
    assert client.get("/api/v1/nowhere/vehicles", headers=bearer).status_code == 404
    assert client.get("/api/v1/nowhere/routes", headers=bearer).status_code == 404


def test_disabled_city_says_why(tmp_path):
    comps = make_components(tmp_path)
    cc = comps.cities["sydney"]
    cc.city, cc.recorder = replace(cc.city, disabled_reason="TFNSW_API_KEY is not set"), None
    key = KeyStore(tmp_path / "api_keys.json").create("test")
    with TestClient(create_app(comps.env, comps)) as client:
        r = client.get(URL, headers={"X-API-Key": key})
    assert r.status_code == 503 and "TFNSW_API_KEY" in r.json()["detail"]


def test_rate_limit(tmp_path):
    comps = make_components(tmp_path)
    comps.limiter = RateLimiter(per_minute=1)
    key = KeyStore(tmp_path / "api_keys.json").create("test")
    with TestClient(create_app(comps.env, comps)) as client:
        assert client.get(URL, headers={"X-API-Key": key}).status_code == 200
        r = client.get(URL, headers={"X-API-Key": key})
    assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= 60
