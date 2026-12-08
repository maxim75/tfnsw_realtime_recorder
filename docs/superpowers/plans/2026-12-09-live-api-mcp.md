# Live Transport API and MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve live Sydney vehicles by line, trip or vehicle over a REST API and an MCP server, from the recorder's memory, protected by API keys.

**Architecture:** The recorder's existing poll callback also fills an in-memory `Fleet` holding each feed's latest poll. Pure query functions read it; a REST router and an MCP server are thin layers over them, sharing one API key store and rate limiter, in the same FastAPI process.

**Tech Stack:** Python 3.12, FastAPI, `gtfs-realtime-bindings`, `mcp>=2.3,<3` (new), pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-09-live-api-mcp-design.md`

## Global Constraints

- Work on a branch `live-api`, not on `main`.
- TDD; `uv run pytest` passes after every task.
- No new TfNSW realtime requests. Recording and the CSV columns (`recorder.writer.FIELDS`) do not change.
- `max_age`: default and maximum `STALE_AFTER_S` (600 s), minimum 1.
- Rate limit: 120 requests per minute per key. MCP `find_vehicles` default `limit`: 100.
- API keys: prefix `tfr_`, stored only as SHA-256 hex in `DATA_DIR/api_keys.json`, accepted from `Authorization: Bearer` or `X-API-Key`, never from the URL, never logged.
- Every query response carries `attribution` from `cities.toml`.
- `.env` holds real credentials and the production bucket: any local run sets `S3_BUCKET=` (empty) and a throwaway `DATA_DIR`.

## Review Focus

1. Just after a restart, or while a feed is failing: the answer shows `fetched_at: null` or a growing `age_s`, not just an empty list (Task 4).
2. A vehicle with no route (`NonTimetabled` trains): found by vehicle or mode, never by route, absent from `/routes`, no crash (Task 4).
3. A filter typed with spaces or another case (`" t2 "`, `mo1300`): still matches (Task 4).
4. A key revoked from the command line while the server runs stops working without a restart (Task 5).
5. MCP called through the public domain rather than `localhost` is not rejected (Task 7).

## File Structure

| File | Responsibility |
|---|---|
| `recorder/routes.py`, `cities.py`, `cities.toml` | line names from several timetable files |
| `recorder/gtfsrt.py` | keep the extra feed fields |
| `recorder/fleet.py` (new) | latest poll of each feed |
| `recorder/query.py` (new) | filtering and response shape |
| `recorder/apikeys.py` (new) | key store, rate limit, command line |
| `recorder/api.py` (new) | REST router |
| `recorder/mcp_server.py` (new) | MCP tools and the key check in front of them |
| `recorder/web.py` | wiring only |

---

### Task 1: Sydney line names from timetable files

**Files:** Modify `recorder/cities.py`, `recorder/routes.py`, `recorder/cities.toml`; Test `tests/test_routes.py`, `tests/test_cities.py`, `tests/test_web.py`

**Interfaces:**
- Produces: `City.static_gtfs: tuple[str, ...]` (empty = none; TOML takes a string or a list). `RouteInfo`'s public methods are unchanged.

- [ ] **Step 1: Check that the ids match (stop here if they do not)**

Ask the user before downloading: the files are TfNSW timetable zips from `https://api.transport.nsw.gov.au`, sizes not reported by the server. Then, with a script outside the repo, for each default Sydney feed fetch the live feed and its schedule zip and print `matched/total` route ids plus five `route_id -> route_short_name` examples.

Schedule URL is `/v1/gtfs/schedule/<feed id>`, except `metro`, which is `/v2/gtfs/schedule/metro`. For `sydneytrains` and `lightrail/innerwest` (live feeds on v2) also try the v2 schedule path and use whichever matches better.

Pass: each feed with vehicles matches at least 95% of its non-empty route ids; `IWL_1c` maps to a `T` line; `9-F1-sj2-1` maps to `F1`. Otherwise report the table to the user and wait.

- [ ] **Step 2: Write the failing tests** in `tests/test_routes.py`

```python
from dataclasses import replace

A, B = "https://x/a", "https://x/b"
TRAINS = "route_id,route_short_name,route_type\nIWL_1c,T2,2\n"
FERRIES = "route_id,route_short_name,route_type\n9-F1-sj2-1,F1,4\n"

def two_sources(sydney):
    return replace(sydney, static_gtfs=(A, B), disabled_reason=None,
                   header_sets=({"Authorization": "apikey k"},))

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
```

Update the existing tests that assume one string or no Sydney timetable: `static_gtfs` assertions in `test_cities.py` become tuples; `test_refresh_noop_without_static_gtfs` uses `replace(sydney, static_gtfs=())`; the saved-cache assertions read `saved["sources"][url]`; `test_build_components_labels_prague_lines_from_cached_routes` expects a Sydney refresher too and checks `static_gtfs[0] not in session.calls`.

- [ ] **Step 3: Run** `uv run pytest tests/test_routes.py -q`. Expected: the new tests FAIL.

- [ ] **Step 4: Implement**

- `cities.py`: parse `static_gtfs` into a tuple.
- `routes.py`: refresh each URL on its own (own `checked` and `Last-Modified`, own `try`, same 24 h rule), send `city.headers` plus `User-Agent`, return early when `city.disabled_reason`. Mapping is the merge in URL order, swapped atomically. Cache: `{"sources": {url: {"checked", "last_modified", "routes"}}}`; a flat cache counts as the first URL's.
- `cities.toml`: add Sydney's `static_gtfs` list with the URLs Step 1 confirmed.

- [ ] **Step 5: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 6: Commit** `git commit -am "Take Sydney line names from TfNSW timetable files"`

---

### Task 2: Keep the extra feed fields

**Files:** Modify `recorder/gtfsrt.py`; Test `tests/test_gtfsrt.py`

**Interfaces:**
- Produces: `Position` gains, after `timestamp` and all defaulting to `None`: `start_date: str`, `start_time: str`, `direction_id: int`, `vehicle_label: str`, `license_plate: str`, `stop_id: str`, `current_status: str`, `occupancy: str`.

- [ ] **Step 1: Write the failing tests**

```python
def fetch_one(msg):
    client = GtfsRtClient(session=FakeSession(FakeResponse(content=msg.SerializeToString())))
    (position,) = client.fetch("https://x", {})
    return position

def vehicle_message():
    msg = gtfs_realtime_pb2.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    ent = msg.entity.add()
    ent.id = "1"
    ent.vehicle.position.latitude, ent.vehicle.position.longitude = -33.8, 151.2
    return msg, ent.vehicle

def test_keeps_service_and_vehicle_details():
    msg, v = vehicle_message()
    v.trip.start_date, v.trip.start_time, v.trip.direction_id = "20261209", "06:05:00", 0
    v.vehicle.label, v.vehicle.license_plate = "13001", "MO1300"
    v.stop_id, v.current_status, v.occupancy_status = "2000", 2, 1
    p = fetch_one(msg)
    assert (p.start_date, p.start_time, p.direction_id) == ("20261209", "06:05:00", 0)
    assert (p.vehicle_label, p.license_plate, p.stop_id) == ("13001", "MO1300", "2000")
    assert (p.current_status, p.occupancy) == ("IN_TRANSIT_TO", "MANY_SEATS_AVAILABLE")

def test_absent_details_are_none():
    p = fetch_one(vehicle_message()[0])
    assert (p.start_date, p.start_time, p.direction_id, p.vehicle_label, p.license_plate,
            p.stop_id, p.current_status, p.occupancy) == (None,) * 8
```

- [ ] **Step 2: Run** `uv run pytest tests/test_gtfsrt.py -q`. Expected: FAIL (`Position` has no `start_date`).
- [ ] **Step 3: Implement** in `_position`. Use `HasField` for `direction_id`, `current_status` and `occupancy_status` (0 is a real value); enum names via the protobuf enum's `Name()`; empty strings become `None`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "Keep trip date, direction, plate and occupancy from feeds"`

---

### Task 3: In-memory fleet

**Files:** Create `recorder/fleet.py`, `tests/test_fleet.py`; Modify `recorder/web.py` (`CityComponents`, `build_components`); Test `tests/test_web.py`

**Interfaces:**
- Produces:
  - `FeedSnapshot(fetched_at: datetime, positions: tuple[Position, ...])`, frozen dataclass
  - `Fleet.publish(feed: str, fetched_at: datetime, positions: Iterable[Position]) -> None`
  - `Fleet.snapshots() -> dict[str, FeedSnapshot]` (a copy; thread safe)
  - `CityComponents.fleet: Fleet` with `field(default_factory=Fleet)`

- [ ] **Step 1: Write the failing tests**

```python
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
```

and in `test_web.py`:

```python
def test_recorder_polls_reach_both_map_and_fleet(tmp_path):
    cc = build(tmp_path, CITIES).cities["sydney"]
    now = datetime.now(tz=timezone.utc)
    cc.recorder._on_positions("buses", now, [Position("a", "t", "2510_333", -33.8, 151.2, None, None, now)])
    assert cc.fleet.snapshots()["buses"].positions[0].vehicle_id == "a"
    assert cc.live.snapshot()["feeds"]["buses"][0][0] == "a"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fleet.py tests/test_web.py -q`. Expected: FAIL (no module `recorder.fleet`).
- [ ] **Step 3: Implement** `Fleet`; in `build_components` pass the recorder an `on_positions` that calls `fleet.publish` then `live.publish`, binding this city's objects (not the loop variable).
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git add recorder tests && git commit -m "Keep each feed's latest poll in memory"`

---

### Task 4: Queries

**Files:** Create `recorder/query.py`, `tests/test_query.py`

**Interfaces:**
- Consumes: `Fleet`, `Position` (Tasks 2, 3), `RouteInfo.label()/mode()`.
- Produces:
  - `VehicleFilter(route=None, trip=None, vehicle=None, mode=None, max_age_s=STALE_AFTER_S)`, frozen
  - `query_vehicles(city, routes, fleet, enabled: Sequence[str], flt: VehicleFilter, now: datetime, limit: int | None = None) -> dict`
  - `query_routes(city, routes, fleet, enabled, now, mode: str | None = None) -> dict`
  - `UnknownCity(Exception)`, `CityUnavailable(Exception)` (message = disabled reason)
  - `live_city(cities: Mapping[str, CityComponents], settings: SettingsStore, city_id: str) -> tuple[CityComponents, tuple[str, ...]]`

Response keys are exactly those in the spec's JSON example; `/routes` replaces `count`/`total`/`truncated`/`vehicles` with `routes: [{"route", "mode", "route_ids", "vehicles"}]`.

- [ ] **Step 1: Write the failing tests.** Set up the Sydney city from `load_cities(env=REPO_ENV)`, a `RouteInfo` with no cache (names come from the pattern), and this fleet:

```python
NOW = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)

def pos(vid, route, age=10, trip="t1", **kw):
    return Position(vehicle_id=vid, trip_id=trip, route_id=route, latitude=-33.8, longitude=151.2,
                    bearing=None, speed=None, timestamp=NOW - timedelta(seconds=age), **kw)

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
```

With `ENABLED = ("buses", "sydneytrains", "metro")` and `find(**kw)` returning the sorted `vehicle_id`s:

```python
assert find(route="333") == ["a", "b"]
assert find(route=" 2510_333 ") == ["a"]
assert find(vehicle="mo1300") == find(vehicle="13001") == find(vehicle="A") == ["a"]
assert find(trip="t2") == ["b"]
assert find(route="333", trip="t2") == ["b"]
assert find(mode="rail") == ["nt"] == find(vehicle="nt")
assert find(route="NonTimetabled.1") == []
assert find(route="  ") == []
assert find(route="380") == ["old"] and find(route="380", max_age_s=300) == []
assert find(route="333", enabled=("metro",)) == []
```

Plus, asserting on the whole response:

```python
r = query_vehicles(city, routes, fleet, ENABLED, VehicleFilter(route="333"), NOW + timedelta(seconds=5), limit=1)
assert (r["count"], r["total"], r["truncated"]) == (1, 2, True)
assert r["attribution"] == "Transport for NSW (CC BY 4.0)"
assert r["generated_at"] == "2026-12-09T11:00:05+11:00"
assert r["feeds"] == [
    {"feed": "buses", "fetched_at": "2026-12-09T11:00:00+11:00", "age_s": 5},
    {"feed": "sydneytrains", "fetched_at": "2026-12-09T11:00:00+11:00", "age_s": 5},
    {"feed": "metro", "fetched_at": None, "age_s": None},
]
assert r["vehicles"][0]["route"] == "333" and r["vehicles"][0]["age_s"] == 15

assert query_routes(city, routes, fleet, ENABLED, NOW)["routes"] == [
    {"route": "333", "mode": "bus", "route_ids": ["2441_333", "2510_333"], "vehicles": 2},
    {"route": "380", "mode": "bus", "route_ids": ["2510_380"], "vehicles": 1},
]
```

For `live_city`: unknown id raises `UnknownCity`; a city loaded with `env={}` (Sydney) raises `CityUnavailable` containing `TFNSW_API_KEY`.

- [ ] **Step 2: Run** `uv run pytest tests/test_query.py -q`. Expected: FAIL (no module `recorder.query`).
- [ ] **Step 3: Implement.** Strip filter strings; one that is blank after stripping matches nothing. `route` compares casefolded against the label and the route id. Vehicles sort by `(route, trip_id, vehicle_id)` with `None` as `""`; routes by `(mode, route)`. Ages are whole seconds, never below 0. Times are ISO 8601 to the second in the city's timezone. A vehicle's `mode` is `routes.mode(city.feed(feed), route_id)`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git add recorder tests && git commit -m "Query live vehicles by line, trip, vehicle and mode"`

---

### Task 5: API keys and rate limit

**Files:** Create `recorder/apikeys.py`, `tests/test_apikeys.py`

**Interfaces:**
- Produces:
  - `KeyStore(path: Path)`: `create(name) -> str` (raises `ValueError` if empty or taken), `revoke(name) -> bool`, `list() -> list[dict]` (`name`, `created_at`), `verify(key: str) -> str | None` (the key's name)
  - `RateLimiter(per_minute: int = 120, clock=time.monotonic)`: `hit(name) -> int | None` (`None` = allowed, else seconds to wait)
  - `key_from_headers(headers: Mapping[str, str]) -> str | None` (expects case-insensitive mapping, as Starlette's)
  - `main(argv: list[str] | None = None) -> int`: `create <name>`, `list`, `revoke <name>`, `--data-dir` (default `DATA_DIR` or `./data`)

- [ ] **Step 1: Write the failing tests**

```python
def test_create_stores_only_a_hash(tmp_path):
    store = KeyStore(tmp_path / "api_keys.json")
    key = store.create("app")
    assert key.startswith("tfr_") and key not in (tmp_path / "api_keys.json").read_text()
    assert store.verify(key) == "app" and store.verify(key + "x") is None
    with pytest.raises(ValueError):
        store.create("app")

def test_revoke_by_another_process_takes_effect(tmp_path):
    server, cli = KeyStore(tmp_path / "k.json"), KeyStore(tmp_path / "k.json")
    key = cli.create("app")
    assert server.verify(key) == "app"
    assert cli.revoke("app") is True
    assert server.verify(key) is None

def test_missing_or_corrupt_file_denies(tmp_path):
    assert KeyStore(tmp_path / "none.json").verify("tfr_x") is None
    (tmp_path / "bad.json").write_text("{nope")
    assert KeyStore(tmp_path / "bad.json").verify("tfr_x") is None

def test_rate_limit_per_key_and_minute():
    now = [0.0]
    limiter = RateLimiter(per_minute=2, clock=lambda: now[0])
    assert [limiter.hit("a"), limiter.hit("a")] == [None, None]
    assert 0 < limiter.hit("a") <= 60
    assert limiter.hit("b") is None
    now[0] = 60.0
    assert limiter.hit("a") is None

def test_key_from_headers():
    assert key_from_headers({"authorization": "Bearer tfr_1"}) == "tfr_1"
    assert key_from_headers({"x-api-key": "tfr_2"}) == "tfr_2"
    assert key_from_headers({"authorization": "Basic abc"}) is None

def test_cli_prints_the_new_key_once(tmp_path, capsys):
    assert main(["--data-dir", str(tmp_path), "create", "app"]) == 0
    key = capsys.readouterr().out.strip().split()[-1]
    assert KeyStore(tmp_path / "api_keys.json").verify(key) == "app"
    assert main(["--data-dir", str(tmp_path), "list"]) == 0
    assert key not in capsys.readouterr().out
```

- [ ] **Step 2: Run** `uv run pytest tests/test_apikeys.py -q`. Expected: FAIL (no module).
- [ ] **Step 3: Implement.** `secrets.token_urlsafe(32)`; compare hashes with `hmac.compare_digest`; write via temp file and `os.replace`, mode 0600; reload when the file's `(inode, mtime_ns, size)` changes; an unreadable file logs an error and denies. Fixed one-minute window. The CLI calls `load_dotenv()` only when `--data-dir` is not given, so tests never load the real `.env`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git add recorder tests && git commit -m "Add API keys with a per-key rate limit"`

---

### Task 6: REST API

**Files:** Create `recorder/api.py`, `tests/test_api.py`; Modify `recorder/web.py`

**Interfaces:**
- Consumes: Task 4's query functions and exceptions; Task 5's `KeyStore`, `RateLimiter`, `key_from_headers`.
- Produces: `build_api_router(cities, settings: SettingsStore, keys: KeyStore, limiter: RateLimiter) -> APIRouter` (prefix `/api/v1`); `Components.limiter: RateLimiter = field(default_factory=RateLimiter)`; `create_app` makes `KeyStore(comps.env.data_dir / "api_keys.json")`.

- [ ] **Step 1: Write the failing tests**

```python
from test_web import AUTH, make_components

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

URL = "/api/v1/sydney/vehicles"

def test_needs_an_api_key(api):
    client, bearer, key = api
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers={"X-API-Key": "tfr_wrong"}).status_code == 401
    assert client.get(URL, auth=AUTH).status_code == 401
    assert client.get(URL, headers={"X-API-Key": key}).status_code == 200
    assert client.get("/api/status", headers=bearer).status_code == 401

def test_vehicles_and_routes(api):
    client, bearer, _ = api
    r = client.get(URL, params={"route": "333"}, headers=bearer)
    assert [v["vehicle_id"] for v in r.json()["vehicles"]] == ["a"]
    assert r.headers["cache-control"] == "no-store"
    routes = client.get("/api/v1/sydney/routes", headers=bearer).json()["routes"]
    assert [x["route"] for x in routes] == ["333"]

@pytest.mark.parametrize("params", [{"route": ""}, {"max_age": 0}, {"max_age": 601}, {"limit": 0}])
def test_bad_parameters(api, params):
    client, bearer, _ = api
    assert client.get(URL, params=params, headers=bearer).status_code == 422

def test_unknown_city(api):
    client, bearer, _ = api
    assert client.get("/api/v1/nowhere/vehicles", headers=bearer).status_code == 404
```

Also: a city whose components have `city=replace(city, disabled_reason="TFNSW_API_KEY is not set")` gives 503 with that text; and with `comps.limiter = RateLimiter(per_minute=1)` set before `create_app`, the second request gives 429 with a `Retry-After` header.

- [ ] **Step 2: Run** `uv run pytest tests/test_api.py -q`. Expected: FAIL (404 instead of 401).
- [ ] **Step 3: Implement** the two GET routes with FastAPI `Query` bounds (`min_length=1` on string filters; `limit` 1–10000, no default). Auth is a router dependency: 401 with `WWW-Authenticate: Bearer`, then 429. Map `UnknownCity` to 404 and `CityUnavailable` to 503. Include the router in `create_app`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git add recorder tests && git commit -m "Add the live vehicle REST API"`

---

### Task 7: MCP server

**Files:** Create `recorder/mcp_server.py`, `tests/test_mcp.py`; Modify `recorder/web.py`, `pyproject.toml`, `uv.lock`

**Interfaces:**
- Consumes: Tasks 4–6.
- Produces:
  - `build_mcp(cities, settings: SettingsStore) -> MCPServer` named `tfnsw-live-transport`, with tools `find_vehicles(city="sydney", route=None, trip=None, vehicle=None, mode=None, max_age_s=600, limit=100) -> dict` and `list_routes(city="sydney", mode=None) -> dict`
  - `ApiKeyGate(app, keys: KeyStore, limiter: RateLimiter)`: ASGI app answering 401 / 429 itself, else calling `app`

- [ ] **Step 1: Add the library** `uv add "mcp>=2.3,<3"`, then read its docs for ASGI mounting (https://py.sdk.modelcontextprotocol.io/run/asgi/). Version 2 renamed `FastMCP` to `MCPServer` (`from mcp.server import MCPServer`).

- [ ] **Step 2: Write the failing tests**

```python
HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}

def rpc(client, headers, method, params=None):
    return client.post("/mcp", headers=HEADERS | headers,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

def call(client, bearer, name, args):
    result = rpc(client, bearer, "tools/call", {"name": name, "arguments": args}).json()["result"]
    return result, result["content"][0]["text"]

def test_needs_an_api_key(api):
    client, _, _ = api
    assert rpc(client, {}, "tools/list").status_code == 401

def test_lists_and_calls_tools(api):
    client, bearer, _ = api
    tools = rpc(client, bearer, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == {"find_vehicles", "list_routes"}
    _, text = call(client, bearer, "find_vehicles", {"route": "333"})
    assert [v["vehicle_id"] for v in json.loads(text)["vehicles"]] == ["a"]

def test_public_host_name_is_accepted(api):
    client, bearer, _ = api
    assert rpc(client, bearer | {"Host": "recorder.example.com"}, "tools/list").status_code == 200

def test_unknown_city_is_a_tool_error(api):
    client, bearer, _ = api
    result, text = call(client, bearer, "find_vehicles", {"city": "nowhere"})
    assert result["isError"] is True and "nowhere" in text
```

Import the `api` fixture from `test_api`. If the installed library expects a different wire format for these calls, adjust the request helper to its docs; the behaviour asserted stays.

- [ ] **Step 3: Run** `uv run pytest tests/test_mcp.py -q`. Expected: FAIL (404 on `/mcp`).

- [ ] **Step 4: Implement.** Each tool's docstring tells an agent what it returns, that `route` is a line name such as `333` or `T2`, that speed is m/s, and that a feed with `fetched_at: null` means no data rather than no vehicles. Tools check `max_age_s` and `limit` against the REST bounds. Report bad arguments, `UnknownCity` and `CityUnavailable` with the library's tool error (`ToolError`) so the message reaches the client. Wire in `create_app`:

```python
mcp = build_mcp(comps.cities, comps.settings)
mcp_app = mcp.streamable_http_app(
    json_response=True, stateless_http=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),  # keys guard it
)
app.router.routes.append(Route("/mcp", endpoint=ApiKeyGate(mcp_app, keys, comps.limiter)))
```

The lifespan must wrap its `yield` in `async with mcp.session_manager.run():` (a mounted app's own lifespan never runs). Recorders must still be stopped if that raises.

- [ ] **Step 5: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 6: Commit** `git add recorder tests pyproject.toml uv.lock && git commit -m "Add an MCP server for live vehicles"`

---

### Task 8: Document and check against live data

**Files:** Modify `README.md`

- [ ] **Step 1: README.** Add "Live API and MCP": creating a key (locally, and `docker compose exec recorder python -m recorder.apikeys create <name>` / the Coolify terminal), both endpoints with `curl` examples, filters, errors, the `claude mcp add` command, the 120/min limit, the attribution duty, HTTPS only, and the regional-feed quota note from the spec. Update the line-name and `--route` text for Sydney.

- [ ] **Step 2: Run locally without uploading**

```bash
S3_BUCKET= DATA_DIR="$(mktemp -d)" uv run main.py
```

It polls TfNSW on the same account as production, so stop it when done.

- [ ] **Step 3: Check with real data.** Create a key in that `DATA_DIR`, wait for a poll, then query one line of each mode (a bus number, a `T` line, `M1`, `F1`, `L1`). Expected: plausible vehicles and a `fetched_at` under a minute old; `list_routes` shows no raw ids such as `1c` or `9-F1-sj2-1` (note any that remain). Add the MCP server with `claude mcp add` and ask it where the `333` buses are. A quiet hour (ferries, light rail at night) can legitimately return none: say so rather than counting it as a pass.

- [ ] **Step 4: Commit** `git commit -am "Document the live API and MCP server"`

## After this plan

Deploying is a Coolify redeploy plus creating keys; no new variables. Recording the extra fields into the CSV files, and the history API, are separate follow-ups (see the spec).
