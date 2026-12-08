# Live Sydney transport API and MCP server: design

Date: 2026-12-09. Status: for review.

## Intent

TfNSW returns every bus and every train at once. Other applications and AI
agents need to ask for one line, one service (a scheduled run) or one vehicle,
using an API key. This first phase answers **live** queries for NSW **from the
recorder's memory**. Historical queries are a later phase.

## Goals

- Query live vehicles by line, route id, trip, vehicle (id, fleet number or
  number plate) and mode.
- The same queries as MCP tools.
- Access only with an API key; keys can be added and revoked without a restart.
- Line names people use (`333`, `T2`, `F1`, `L1`, `M1`).
- No extra realtime requests to TfNSW, however many clients ask.

## Non-goals

- History, trails or playback through the new API.
- Recording the extra fields into the CSV files (see "Later").
- Browser clients (no CORS), OAuth, user accounts, per-key permissions.
- Arrival predictions, stop names, trip updates, alerts.

## Anti-goals

- API load or a failure in it must never stop or delay recording.
- An empty answer must never look the same as "we have no data right now".

## Constraints

- One service, one instance (as today); Python 3.12, FastAPI, deployed on Coolify.
- Sydney's TfNSW limits (5 requests/s, 60,000/day) are shared with recording.
- TfNSW data is CC BY 4.0: every response carries the attribution.
- "NSW" means the feeds switched on for Sydney. 10 are on by default; the other
  regional feeds are off. All 23 at 30 s would be 66,240 requests/day, over the
  quota; at 40 s it is 49,680.

## Approaches

| Approach | Trade-off | |
|---|---|---|
| New in-memory snapshot beside the map's `LiveHub`, served by the same process | Smallest change; shares CPU with recording (a query is a scan of a few thousand rows) | **Chosen** |
| Serve from `LiveHub` as it is | Its compact reports have no trip id, service date or plate | Rejected |
| Separate API service fed by the recorder's event stream | Isolates load, but a second service to deploy and secure | Rejected for now |

## Design

### Data

The recorder already hands every successful poll to the live map. It will also
hand it to a `Fleet`, which keeps **the latest poll of each feed** and nothing
older. A vehicle that leaves the feed leaves the answers. `Position` gains the
fields TfNSW sends and we drop today: service date and start time, direction,
vehicle label, number plate, current stop, stop status and occupancy.

Memory is empty after a restart until the first poll (about 30 s).

At query time a vehicle is returned only if its feed is switched on and its GPS
report is at most `max_age` seconds old (default and maximum 600).

### REST

Header `Authorization: Bearer <key>` (or `X-API-Key: <key>`).

```
GET /api/v1/{city}/vehicles?route=&trip=&vehicle=&mode=&max_age=&limit=
GET /api/v1/{city}/routes?mode=
```

`city` is `sydney`. The same code serves the other configured cities, but they
are not part of this phase's checks. Filters combine with AND. `route` matches
the line name or the full route id, ignoring case; `vehicle` matches the vehicle
id, label or plate, ignoring case; `trip` matches the trip id.

```json
{
  "city": "sydney",
  "generated_at": "2026-12-09T08:15:04+11:00",
  "attribution": "Transport for NSW (CC BY 4.0)",
  "feeds": [{"feed": "buses", "fetched_at": "2026-12-09T08:14:51+11:00", "age_s": 13}],
  "count": 1, "total": 1, "truncated": false,
  "vehicles": [{
    "feed": "buses", "mode": "bus", "route": "333", "route_id": "2510_333",
    "trip_id": "2209222", "start_date": "20261209", "start_time": "08:05:00",
    "direction_id": null, "vehicle_id": "43054_219910541_2510_333",
    "vehicle_label": "13001", "license_plate": "MO1300",
    "latitude": -33.88949, "longitude": 151.24927, "bearing": 277.0, "speed": 5.7,
    "timestamp": "2026-12-09T08:14:40+11:00", "age_s": 24,
    "stop_id": null, "current_status": null, "occupancy": "MANY_SEATS_AVAILABLE"
  }]
}
```

Speed is m/s. `vehicle_label` means what the operator puts there: a fleet number
on buses, a trip description on trains and ferries.

`feeds` lists every switched-on feed; `fetched_at` is null until it has been
polled successfully. Errors: 401 no or bad key, 404 unknown city, 422 bad
parameter, 429 over the rate limit, 503 city disabled.

`/routes` returns the lines that have vehicles now:
`{"route", "mode", "route_ids", "vehicles"}`.

### MCP

Streamable HTTP at `/mcp` in the same service, with the same keys and limits.
Two tools: `find_vehicles` (the `/vehicles` filters, `limit` default 100 so an
agent's context is not flooded) and `list_routes`. Built with the official `mcp`
Python library, version 2.x.

```bash
claude mcp add --transport http tfnsw https://<domain>/mcp --header "Authorization: Bearer <key>"
```

Clients that cannot send a header (claude.ai connectors may be one; not
verified) are not supported in this phase.

### API keys

Created with `python -m recorder.apikeys create <name>`, shown once, stored as
SHA-256 hashes in `DATA_DIR/api_keys.json`. `list` and `revoke` complete the
tool. Each key may make 120 requests per minute (REST and MCP together). The
admin password does not work on the new API, and API keys do not open the
admin pages.

### Line names

Sydney has no timetable configured, so trains show as `1c` and ferries as
`9-F1-sj2-1`. We add TfNSW's per-mode timetable files (`static_gtfs` becomes a
list) and read `routes.txt` from each, daily, with the TfNSW key. If one fails,
the others still apply and the old names remain. This also changes names on the
map, playback and exports (`--route 1c` becomes `--route T2`).

Unverified: that the route ids in those files match the live feeds. The plan
checks this first. The files' sizes are unknown (the server does not report
them), and the bus one may be large.

## Calls made without asking

Query parameters instead of ids in the path (vehicle ids contain spaces); latest
poll only, no trail; 600 s maximum age; 120 requests/minute; two MCP tools; MCP
host-name checking off (it would reject the public domain, and every request
needs a key).

## Left to the builder

Internal structure of the new modules beyond the interfaces in the plan; wording
of error messages and the README.

## Later

- **Record the extra fields.** Plate, service date and direction are lost for
  every day they are not written to the CSV files. This is a small, separate
  change once `Position` carries them, and worth doing soon.
- **History API** (daily Parquet files or a database), still to be chosen.
