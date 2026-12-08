import io
import json
import logging
import threading
import time
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
import requests

from recorder.cities import load_cities
from recorder.routes import MODE_BY_ROUTE_TYPE, RouteInfo, RouteRefresher

ROUTES_TXT = (
    "route_id,agency_id,route_short_name,route_long_name,route_type\n"
    "L992,1,B,\"Metro, line B\",1\n"
    "L22,1,22,Tram 22,0\n"
    "L100,1,,\"Long only\",3\n"
    "L200,1,,,2\n"
    "L300,1,S1,Rail,109\n"
    "L400,1,X,Weird,9999\n"
)


def _zip(routes_txt: str = ROUTES_TXT, bom: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("stops.txt", "stop_id\n1\n")
        zf.writestr("routes.txt", ("﻿" if bom else "") + routes_txt)
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._body), 7):
            yield self._body[i : i + 7]

    def close(self):
        pass


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def cities():
    return load_cities(env={})


@pytest.fixture
def prague(cities):
    return cities["prague"]


@pytest.fixture
def sydney(cities):
    return cities["sydney"]


def _ok(body=None, last_modified="Wed, 01 Jan 2026 00:00:00 GMT"):
    return FakeResponse(200, _zip() if body is None else body, {"Last-Modified": last_modified})


def test_mode_table():
    assert MODE_BY_ROUTE_TYPE[0] == "tram"
    assert MODE_BY_ROUTE_TYPE[1] == "metro"
    assert MODE_BY_ROUTE_TYPE[2] == "rail"
    assert MODE_BY_ROUTE_TYPE[3] == "bus"
    assert MODE_BY_ROUTE_TYPE[4] == "ferry"
    assert MODE_BY_ROUTE_TYPE[6] == "cable"
    assert MODE_BY_ROUTE_TYPE[11] == "trolleybus"
    assert MODE_BY_ROUTE_TYPE[117] == "rail"
    assert MODE_BY_ROUTE_TYPE[209] == "bus"
    assert MODE_BY_ROUTE_TYPE[405] == "metro"
    assert MODE_BY_ROUTE_TYPE[716] == "bus"
    assert MODE_BY_ROUTE_TYPE[906] == "tram"
    assert MODE_BY_ROUTE_TYPE[1000] == "ferry"
    assert MODE_BY_ROUTE_TYPE[1307] == "cable"


def test_refresh_builds_labels_and_modes(prague, tmp_path):
    session = FakeSession(_ok())
    info = RouteInfo(prague, tmp_path, session=session)
    info.refresh()
    feed = prague.feeds[0]
    assert info.label("L992") == "B"
    assert info.mode(feed, "L992") == "metro"
    assert info.label("L22") == "22"
    assert info.mode(feed, "L22") == "tram"
    assert info.label("L100") == "Long only"
    assert info.mode(feed, "L100") == "bus"
    assert info.label("L200") == "L200"
    assert info.mode(feed, "L200") == "rail"
    assert info.mode(feed, "L300") == "rail"
    assert info.mode(feed, "L400") == "other"
    assert session.calls[0][0] == prague.static_gtfs[0]
    assert session.calls[0][1]["stream"] is True
    assert list(tmp_path.iterdir()) == [tmp_path / "routes.json"]


def test_refresh_without_bom(prague, tmp_path):
    info = RouteInfo(prague, tmp_path, session=FakeSession(_ok(_zip(bom=False))))
    info.refresh()
    assert info.label("L992") == "B"


def test_unknown_route_uses_raw_id_and_feed_mode(prague, tmp_path):
    info = RouteInfo(prague, tmp_path, session=FakeSession())
    feed = prague.feeds[0]
    assert info.label("nope") == "nope"
    assert info.label(None) == ""
    assert info.mode(feed, "nope") == feed.mode
    assert info.mode(feed, None) == feed.mode


def test_pattern_label_without_gtfs(sydney, tmp_path):
    info = RouteInfo(sydney, tmp_path, session=FakeSession())
    assert info.label("2510_333") == "333"
    assert info.label("plain") == "plain"
    assert info.label(None) == ""
    assert info.mode(sydney.feeds[0], "2510_333") == sydney.feeds[0].mode


def test_refresh_noop_without_static_gtfs(sydney, tmp_path):
    session = FakeSession()
    RouteInfo(replace(sydney, static_gtfs=(), disabled_reason=None), tmp_path, session=session).refresh()
    assert session.calls == []
    assert not (tmp_path / "routes.json").exists()


def test_cache_loaded_in_init_and_reused_when_download_fails(prague, tmp_path):
    now = [1_700_000_000.0]
    RouteInfo(prague, tmp_path, session=FakeSession(_ok()), clock=lambda: now[0]).refresh()
    now[0] += 48 * 3600
    session = FakeSession(requests.ConnectionError("boom"))
    info = RouteInfo(prague, tmp_path, session=session, clock=lambda: now[0])
    assert info.label("L992") == "B"
    assert session.calls == []  # nothing fetched at construction
    info.refresh()  # fails, does not raise
    assert len(session.calls) == 1
    assert info.label("L992") == "B"


def test_refresh_failure_logs_warning(prague, tmp_path, caplog):
    info = RouteInfo(prague, tmp_path, session=FakeSession(FakeResponse(500)))
    with caplog.at_level(logging.WARNING):
        info.refresh()
    assert caplog.records
    assert info.label("L992") == "L992"


def test_bad_zip_does_not_raise_or_leave_temp(prague, tmp_path):
    info = RouteInfo(prague, tmp_path, session=FakeSession(_ok(b"not a zip")))
    info.refresh()
    assert list(tmp_path.iterdir()) == []


def test_corrupt_cache_is_ignored(prague, tmp_path):
    (tmp_path / "routes.json").write_text("{nope")
    info = RouteInfo(prague, tmp_path, session=FakeSession())
    assert info.label("x") == "x"


def test_refresh_skipped_when_cache_fresh(prague, tmp_path):
    now = [1_700_000_000.0]
    RouteInfo(prague, tmp_path, session=FakeSession(_ok()), clock=lambda: now[0]).refresh()
    now[0] += 23 * 3600
    session = FakeSession()
    RouteInfo(prague, tmp_path, session=session, clock=lambda: now[0]).refresh()
    assert session.calls == []


def test_refresh_uses_if_modified_since_and_304_updates_check_time(prague, tmp_path):
    now = [1_700_000_000.0]
    RouteInfo(prague, tmp_path, session=FakeSession(_ok()), clock=lambda: now[0]).refresh()
    now[0] += 25 * 3600
    session = FakeSession(FakeResponse(304))
    info = RouteInfo(prague, tmp_path, session=session, clock=lambda: now[0])
    info.refresh()
    headers = session.calls[0][1]["headers"]
    assert headers["If-Modified-Since"] == "Wed, 01 Jan 2026 00:00:00 GMT"
    assert info.label("L992") == "B"
    saved = json.loads((tmp_path / "routes.json").read_text())["sources"][prague.static_gtfs[0]]
    assert saved["checked"] == now[0]
    assert saved["last_modified"] == "Wed, 01 Jan 2026 00:00:00 GMT"
    # checked again within 24 h: no request
    now[0] += 3600
    session2 = FakeSession()
    RouteInfo(prague, tmp_path, session=session2, clock=lambda: now[0]).refresh()
    assert session2.calls == []


def test_refresh_replaces_mapping(prague, tmp_path):
    now = [1_700_000_000.0]
    info = RouteInfo(prague, tmp_path, session=FakeSession(_ok(), _ok(_zip("route_id,route_short_name,route_type\nL1,Z,3\n"))), clock=lambda: now[0])
    info.refresh()
    now[0] += 25 * 3600
    info.refresh()
    assert info.label("L1") == "Z"
    assert info.label("L992") == "L992"
    assert isinstance(Path(tmp_path / "routes.json").read_text(), str)



class CountingRoutes:
    def __init__(self, until=1):
        self.calls = 0
        self.until = until
        self.reached = threading.Event()

    def refresh(self, stop=None):
        self.calls += 1
        if self.calls >= self.until:
            self.reached.set()


def test_refresher_refreshes_at_start_and_then_periodically():
    routes = CountingRoutes(until=3)
    refresher = RouteRefresher(routes, "prague", interval=0.01)
    refresher.start()
    assert routes.reached.wait(5)
    refresher.stop(timeout=5)
    assert not refresher.alive
    calls = routes.calls
    time.sleep(0.05)
    assert routes.calls == calls  # stopped


def test_refresher_does_not_wait_for_the_first_interval():
    routes = CountingRoutes()
    refresher = RouteRefresher(routes, "prague", interval=3600)
    refresher.start()
    assert routes.reached.wait(5)
    refresher.stop(timeout=5)
    assert routes.calls == 1 and not refresher.alive


def test_prepare_routes_refreshes_and_warns_when_mapping_stays_empty(prague, tmp_path, caplog):
    from recorder.routes import prepare_routes

    assert prepare_routes(prague, tmp_path / "a", session=FakeSession(_ok())).label("L992") == "B"
    empty = prepare_routes(prague, tmp_path / "b", session=FakeSession(requests.ConnectionError("down")))
    assert empty.label("L992") == "L992"
    assert "raw route ids" in caplog.text


# -- several timetable files ------------------------------------------------------

A, B = ("https://api.transport.nsw.gov.au/a", "https://api.transport.nsw.gov.au/b")
TRAINS = "route_id,route_short_name,route_type\nIWL_1c,T2,2\n"
FERRIES = "route_id,route_short_name,route_type\n9-F1-sj2-1,F1,4\n"


def two_sources(sydney):
    return replace(sydney, static_gtfs=(A, B), disabled_reason=None, header_sets=({"Authorization": "apikey k"},))


def test_refresh_merges_sources_and_sends_city_headers(sydney, tmp_path):
    session = FakeSession(_ok(_zip(TRAINS)), _ok(_zip(FERRIES)))
    info = RouteInfo(two_sources(sydney), tmp_path, session=session)
    info.refresh()
    assert (info.label("IWL_1c"), info.label("9-F1-sj2-1")) == ("T2", "F1")
    assert [kw["headers"]["Authorization"] for _, kw in session.calls] == ["apikey k"] * 2


def test_one_failing_source_keeps_the_others(sydney, tmp_path):
    session = FakeSession(requests.ConnectionError("down"), _ok(_zip(FERRIES)))
    info = RouteInfo(two_sources(sydney), tmp_path, session=session)
    info.refresh()
    assert info.label("9-F1-sj2-1") == "F1"
    assert info.label("IWL_1c") == "1c"  # pattern fallback


def test_old_flat_cache_still_loads(prague, tmp_path):
    (tmp_path / "routes.json").write_text(json.dumps(
        {"checked": 0, "last_modified": None, "routes": {"L992": ["B", "metro"]}}))
    assert RouteInfo(prague, tmp_path).label("L992") == "B"


def test_disabled_city_downloads_nothing(sydney, tmp_path):
    session = FakeSession()
    RouteInfo(replace(sydney, static_gtfs=(A,)), tmp_path, session=session).refresh()
    assert session.calls == []  # the sydney fixture has no API key


def test_pauses_between_timetable_requests(sydney, tmp_path, monkeypatch):
    pauses = []
    monkeypatch.setattr("recorder.routes.time.sleep", pauses.append)
    RouteInfo(two_sources(sydney), tmp_path, session=FakeSession(_ok(), _ok())).refresh()
    assert pauses == [1.0]  # TfNSW's 5 req/s is shared with recording


def test_stop_ends_a_refresh_between_timetables(sydney, tmp_path):
    session = FakeSession(_ok(), _ok())
    stop = threading.Event()
    stop.set()
    RouteInfo(two_sources(sydney), tmp_path, session=session).refresh(stop)
    assert len(session.calls) == 1  # shutting down: the second download is not started


def test_api_key_is_not_sent_to_another_host(sydney, tmp_path):
    city = replace(two_sources(sydney), static_gtfs=("https://elsewhere.example/gtfs.zip",))
    session = FakeSession(_ok(_zip(TRAINS)))
    RouteInfo(city, tmp_path, session=session).refresh()
    assert "Authorization" not in session.calls[0][1]["headers"]
