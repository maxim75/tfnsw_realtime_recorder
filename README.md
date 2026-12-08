# tfnsw-realtime-recorder

Records **live vehicle positions** (GTFS-Realtime) of several cities (Sydney
from Transport for NSW, Prague from PID/Golemio and Kyiv from Kyivpastrans are
configured) into
10-minute gzipped CSV files per feed and uploads each finished file to
S3-compatible storage (Hetzner Object Storage). One service records every
configured city. A small web page shows each city's status and lets you switch
feeds on/off and change the polling interval. Feeds are plain GTFS-Realtime
URLs, configured per city in `recorder/cities.toml` (see [Cities](#cities)).

## Configuration

| Variable | Required | Notes |
|---|---|---|
| `TFNSW_API_KEY` | for Sydney | TfNSW Open Data key with *Realtime Vehicle Positions* enabled. Without it Sydney is disabled (logged and shown on the status page) and the other cities keep recording |
| `TFNSW_API_KEY_2` | no | second TfNSW key. Requests alternate between the two keys. Sydney's rate limit (5 req/s) and daily quota (60,000) stay the same: TfNSW applies them per account, so a second key from the same account does not raise them |
| `ADMIN_USER`, `ADMIN_PASSWORD` | yes | basic-auth login for the web page |
| `S3_BUCKET` | to upload | without it, finished files stay in `DATA_DIR/complete/` |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | with `S3_BUCKET` | Hetzner Console → Security → S3 credentials |
| `S3_ENDPOINT_URL` | for Hetzner | `https://nbg1.your-objectstorage.com` |
| `S3_REGION` | no | derived from the Hetzner endpoint (`nbg1`) |
| `S3_PREFIX` | no | overrides Sydney's prefix only (default `vehiclepos`); other cities use the `s3_prefix` in `cities.toml` |
| `CITIES_FILE` | no | path of an alternative cities file (default `recorder/cities.toml`) |
| `DATA_DIR` | no | default `/data` in Docker, `./data` with `main.py` |
| `PORT` | no | default `8729` |

Prague and Kyiv need no API key. Each city's feeds and interval are set on the web
page and stored in `DATA_DIR/settings.json` (defaults come from `cities.toml`:
10 Sydney-area feeds every 30 s; Prague's and Kyiv's single feed every 30 s).

## Cities

Cities are defined in `recorder/cities.toml`, one top-level section per city
(the section name is the city id: lowercase letters, digits and `-`). The
first enabled city is the default one. Trimmed example:

```toml
[prague]
name = "Prague"
timezone = "Europe/Prague"
center = [14.44, 50.08]               # lon, lat of the map start
zoom = 11
s3_prefix = "vehiclepos/city=prague"
attribution = "Golemio / PID (CC BY 4.0)"
interval = 30                         # default poll interval, s
max_requests_per_second = 1
static_gtfs = "https://data.pid.cz/PID_GTFS.zip"   # optional, see below
default_feeds = ["all"]

  [[prague.feeds]]
  id = "all"
  url = "https://api.golemio.cz/v2/vehiclepositions/gtfsrt/vehicle_positions.pb"
  mode = "bus"     # fallback when a route is not in routes.txt
```

Optional settings: `daily_quota` (requests/day, shown and warned about on the
status page; Sydney only), `headers` (e.g.
`{ Authorization = "apikey ${TFNSW_API_KEY}" }`, or a list of such tables
for several API keys) and `route_label`.

**Adding a city:** you need a GTFS-Realtime *vehicle positions* feed (a URL
returning the protobuf). Add a section like the one above with at least
`name`, `timezone`, `center`, `zoom`, `s3_prefix`, `attribution`, `interval`,
`max_requests_per_second`, `default_feeds` and one or more `[[<id>.feeds]]`
(`id`, `url`, `mode`). Then:

- `static_gtfs` (optional) is the URL of the city's static GTFS zip, or a list
  of URLs. The recorder reads `routes.txt` from each (refreshed daily) for line
  names and modes (bus, tram, rail, ...); without it, vehicles show the route id
  and the feed's `mode`. The city's `headers` are sent with these downloads only
  when the host is one its feeds use. Sydney lists TfNSW's per-mode timetables,
  which give `T2`, `F1` and `L1` in place of `1c`, `9-F1-sj2-1` and `IWLR-191`.
  Together they are about 160 MB (the bus one 100 MB), downloaded on the first
  start or first export in a data directory and again when TfNSW changes them.
- `route_label` (optional) is `{ pattern = '<regex>' }` with a named group
  `label` that extracts the displayed line name from the route id, e.g.
  Sydney's `_(?P<label>[^_]+)$` turns `2510_333` into `333`.
- `headers` (optional) are sent with every request; `${ENV_NAME}` is replaced
  by that environment variable. A list of header tables (one per API key)
  makes requests rotate through them; `max_requests_per_second` and
  `daily_quota` still apply to the city as a whole (TfNSW counts them per
  account, not per key). A header table with an unset variable is skipped; if none is
  left, the city is loaded as disabled and the others keep running.
- Restart the service. No code changes are needed.

**Where data goes.** In S3, each city has its own prefix: Sydney keeps the
existing `vehiclepos/feed=…`, Prague uses `vehiclepos/city=prague/feed=…`
and Kyiv `vehiclepos/city=kyiv/feed=…` (same layout below the prefix, see [Output](#output)). Locally, each city has
its own folder, `DATA_DIR/<city>/{open,complete,playback}`. On the first start
after upgrading from the single-city version, the old `DATA_DIR/open`,
`complete` and `playback` folders are moved to `DATA_DIR/sydney/` automatically
(once; nothing to do by hand).

## Feeds

Recorded by default (switch any feed on or off on the web page):

`buses`, `sydneytrains`, `metro`, `nswtrains`, `ferries/sydneyferries`,
`ferries/MFF`, `lightrail/cbdandsoutheast`, `lightrail/innerwest`,
`lightrail/parramatta`, `regionbuses/sydneysurrounds`

Also available:

`lightrail/newcastle`, `regionbuses/centralwestandorana`,
`regionbuses/centralwestandorana2`, `regionbuses/farwest`,
`regionbuses/newcastlehunter`, `regionbuses/newenglandnorthwest`,
`regionbuses/northcoast`, `regionbuses/northcoast2`, `regionbuses/northcoast3`,
`regionbuses/riverinamurray`, `regionbuses/riverinamurray2`,
`regionbuses/southeasttablelands`, `regionbuses/southeasttablelands2`

These are Sydney's feeds. Each feed's URL (and so its API version) is set in
`recorder/cities.toml`: `sydneytrains`, `metro` and `lightrail/innerwest` use
`/v2/gtfs/vehiclepos/`, everything else `/v1/gtfs/vehiclepos/`. On
2026-10-16, `sydneytrains` and `lightrail/innerwest` returned 404 on v1, v1
`metro` had not updated for about two years, and no other feed existed on v2.

The web page shows each feed's version and marks a feed **stale** when its
newest GPS report is more than 10 minutes old (also logged as a warning).
`ferries/MFF` was stale (about 107 days) when this was written.

Prague has a single feed, `all` (every PID vehicle: buses, trams, metro, trains
and ferries; line names and modes come from PID's static GTFS).

Kyiv has a single feed, `all`: the trams, trolleybuses and buses of the
municipal operator Kyivpastrans (about 170 vehicles at a time when this was
written; private minibuses and the metro are not in the feed). Line names and
modes come from the static GTFS on the
[Kyiv open data portal](https://data.kyivcity.gov.ua/dataset/rozklad-rukhu-miskoho-elektrychnoho-ta-avtomobilnoho-transportu-dep-transport).
Both URLs in `cities.toml` are the portal's links, which redirect to the
operator's servers over plain HTTP. The operator notes that its GPS comes from
the fare-payment equipment, so positions are coarser than in the other cities.
The data is under the portal's Open Data Licence (free for personal and
commercial use):
<https://data.kyivcity.gov.ua/dataset/dani-pro-mistseznakhodzhennia-miskoho-elektrychnoho-ta-pasazhyrskoho-avtomobilnoho-tra-dep-transport>.

### Prague data licence

Prague data comes from PID (Prague Integrated Transport) through the Golemio
API. PID's open-data page states the data is under CC BY (credit the author and
indicate changes): <https://pid.cz/en/?p=131727>. The real-time feed's own
terms were not confirmed separately. For systematic use, contact
opendata@pid.cz. The map shows the attribution configured as `attribution` in
`cities.toml`.

## Run locally

Put the variables in `.env`, then:

```bash
uv run main.py
```

Open <http://127.0.0.1:8729> and log in with `ADMIN_USER` / `ADMIN_PASSWORD`.

Tests:

```bash
uv run pytest
```

### With Docker Compose

`compose.yaml` builds the image and runs it with the variables from `.env`, a
`recorder-data` volume for `/data`, a 35 s stop grace period (so the open
window is uploaded on stop), automatic restarts and rotated logs:

```bash
docker compose up -d --build
```

Open <http://127.0.0.1:8729> (set `RECORDER_PORT=8080` in the shell or `.env`
to publish another port). Follow the logs with `docker compose logs -f`; stop
with `docker compose down` (add `-v` to also delete the recordings volume).
Tools run inside the container, for example:

```bash
docker compose exec recorder python -m recorder.playback --city sydney --date yesterday
```

Don't run it while the Coolify deployment records into the same bucket:
every feed would be recorded twice.

## Output

Each feed gets one file per 10-minute window (in the city's local time; Sydney shown), e.g. 12:10–12:20:

```
vehiclepos/feed=buses/date=2026-10-16/buses_2026-10-16T12-10+1100.csv.gz
```

The `+1100`/`+1000` offset keeps the repeated hour at the end of daylight
saving unique (Prague's looks like `vehiclepos/city=prague/feed=all/date=…/all_…+0200.csv.gz`). A window cut short by a restart, or a feed switched off and on
again, continues in `..._p2.csv.gz`; existing objects are never overwritten.
An upload retried after an ambiguous failure (e.g. a timeout after S3 stored
the object) can occasionally create a `_pN` duplicate; deduplicate on
`vehicle_id` + `timestamp` downstream.

Hetzner Object Storage rejects a share of valid requests with HTTP 403
(about 15% in testing); an immediate retry succeeds. The uploader retries a
403 up to 3 times within the same upload before treating it as a failure, so
occasional `403`/`AccessDenied` lines in the logs are expected. A persistent
403 on every upload means the credentials or bucket name are wrong.

| column | notes |
|---|---|
| `fetched_at` | when the recorder polled (city local time) |
| `timestamp` | GPS report time from the vehicle |
| `vehicle_id`, `trip_id`, `route_id` | GTFS identifiers |
| `latitude`, `longitude` | WGS84 |
| `bearing`, `speed` | degrees / m/s; empty when the feed doesn't provide them |
| `start_date`, `start_time` | the trip's service date (`YYYYMMDD`) and scheduled start (`HH:MM:SS`, past `24:00:00` for trips after midnight) |
| `direction_id` | `0` or `1`, the trip's direction along its route |
| `vehicle_label` | fleet number on buses; a trip description on trains and ferries |
| `license_plate` | number plate |
| `stop_id` | GTFS stop the vehicle is at or heading to (see `current_status`) |
| `current_status` | `INCOMING_AT`, `STOPPED_AT` or `IN_TRANSIT_TO` |
| `occupancy` | how full the vehicle is, e.g. `MANY_SEATS_AVAILABLE`, `STANDING_ROOM_ONLY` |

A row is written only when a vehicle's GPS timestamp changes, so a change of
`current_status` or `occupancy` alone is not recorded. Columns from
`start_date` on are empty when a feed doesn't send them (when this was written,
Sydney's buses sent no `direction_id`, `stop_id` or `current_status`, and
Sydney Trains no `start_date` or `start_time`), and files recorded before they
were added stop at `speed`. The extra columns make files about 36% larger for
Sydney and 20–25% for Prague and Kyiv.

Read with DuckDB. `union_by_name` keeps the new columns when old and new files
are read together (the day of the upgrade has both), and `sample_size = -1`
types each column from every row; guessing from the first rows fails on a later
value such as a `start_time` of `25:10:00`:

```sql
SELECT * FROM read_csv('s3://<bucket>/vehiclepos/feed=buses/date=2026-10-16/*.csv.gz',
                       hive_partitioning = true, union_by_name = true, sample_size = -1);
```

## Web pages and API

All pages use the same login (`ADMIN_USER` / `ADMIN_PASSWORD`). Other
applications use the [Live API and MCP server](#live-api-and-mcp-server), which
take API keys instead.

- **Status page `/`:** one tab per city (the first enabled city is shown by
  default). A city without its credentials shows as disabled with the reason.
- **Map `/map`:** a city picker at the top. The city and, in Playback, the time
  are in the URL hash, so links can be shared: `/map#prague` opens Prague live,
  `/map#prague/17:30` opens Prague playback at 17:30 (city local time).
- **API:** `/api/status`, `/api/settings` (PUT), `/api/live`,
  `/api/live/stream` and `/api/history/window` take `?city=<id>`; without it
  they use the default city (the first enabled one: Sydney unless it is disabled). `/api/cities` lists the cities with their
  timezone, map centre, attribution, modes and whether they are enabled. An
  unknown city returns 404.

## Live API and MCP server

Other applications and AI agents can ask where one line, one service or one
vehicle is **right now**. Answers come from the recorder's memory (the latest
poll of each switched-on feed), so they add no TfNSW requests. There is no
history through this API yet.

### API keys

```bash
uv run python -m recorder.apikeys create my-app     # prints the key once
uv run python -m recorder.apikeys list
uv run python -m recorder.apikeys revoke my-app
```

On a server, run it inside the container (Coolify: the **Terminal** tab):

```bash
docker compose exec recorder python -m recorder.apikeys create my-app
```

Keys are stored as hashes in `DATA_DIR/api_keys.json`; changes apply without a
restart. Send a key as `Authorization: Bearer <key>` or `X-API-Key: <key>`,
over HTTPS only. Each key may make 120 requests a minute, REST and MCP
together. API keys do not open the web pages, and the admin login does not work
here.

### REST

```bash
curl -H "Authorization: Bearer $KEY" "https://<domain>/api/v1/sydney/vehicles?route=333"
```

```bash
curl -H "Authorization: Bearer $KEY" "https://<domain>/api/v1/sydney/routes?mode=rail"
```

`/api/v1/{city}/vehicles` takes these optional filters, which combine:

| parameter | matches |
|---|---|
| `route` | line name (`333`, `T2`, `F1`, `L1`, `M1`) or full route id, any case |
| `trip` | trip id of one scheduled service |
| `vehicle` | vehicle id, fleet number or number plate, any case |
| `mode` | `bus`, `rail`, `metro`, `tram`, `ferry` |
| `max_age` | oldest GPS report to include, 1–600 s (default 600) |
| `limit` | most vehicles to return, 1–10000 (default all) |

A line name can belong to more than one mode (a bus and a TrainLink coach may
share a number); add `mode` when it matters.

Each answer has `generated_at`, `attribution`, `feeds` and, for vehicles,
`count`, `total`, `truncated` and `vehicles` (position, bearing, `speed` in
m/s, GPS `timestamp` and `age_s`, trip id, service date and start time,
direction, vehicle id, label, number plate, stop and occupancy; fields a feed
does not send are null). `vehicle_label` is a fleet number on buses and a trip
description on trains and ferries. **Check `feeds`:** `fetched_at: null` or a
large `age_s` means there is no current data (just restarted, or the feed is
failing), not that no vehicles are running.

`/api/v1/{city}/routes` lists the lines with vehicles now: `route`, `mode`,
`route_ids`, `vehicles`.

Errors: 401 missing or wrong key, 404 unknown city, 422 bad parameter, 429 over
the rate limit (see `Retry-After`), 503 city disabled.

### MCP

The same data is an MCP server (streamable HTTP) at `/mcp`, with the tools
`find_vehicles` (the filters above, `max_age_s` and `limit`, default 100) and
`list_routes`. For Claude Code:

```bash
claude mcp add --transport http tfnsw https://<domain>/mcp --header "Authorization: Bearer <key>"
```

Clients need to be able to send a header; there is no OAuth sign-in.

### Notes

- Transport for NSW data is CC BY 4.0: anyone you pass it to must be credited
  with the `attribution` text.
- "NSW" means the Sydney feeds switched on. Most regional bus feeds are off by
  default; all 23 feeds at 30 s would be 66,240 requests a day, over the 60,000
  quota (at 40 s it is 49,680).

## Live map

`/map` shows every vehicle the recorder is
polling in the selected city on a zoomable map (Sydney shown below), moving smoothly. It uses
[MapLibre GL JS](https://maplibre.org) with [OpenFreeMap](https://openfreemap.org)
vector tiles (no API key) and [deck.gl](https://deck.gl) WebGL layers for the
vehicles.

- **Data:** the recorder passes every poll to an in-memory live view. The page
  loads the recent reports from `/api/live`, then receives new ones over
  Server-Sent Events from `/api/live/stream`. This adds no TfNSW requests.
- **Smooth motion:** vehicles are drawn about 60 s in the past (the **Delay**
  option), between two reports the page already has, and interpolated every
  frame. Positions update every poll (30 s by default), and TfNSW data is
  10–15 s old when polled, so the map shows Sydney as it was about a minute
  ago. Movement between reports is a straight line, not along the road.
- **Options:** filter by mode (buses, trains, metro, TrainLink, ferries, light
  rail, regional buses) and by route (`333, 380`), colour by route, speed or
  mode, show fading trails. Zoomed in, vehicles become arrows pointing in their
  direction of travel, with route numbers. Hover for vehicle, speed and report
  time.
- A vehicle disappears 2.5 minutes after its last report (end of trip, out of
  service). Only enabled feeds appear on the map.

### Playback

The **Playback** tab replays recorded data on the same map: pick a date and
time (city local time), drag the time slider across the day, and play or pause
(space bar) at 1× to 120×. It opens 30 minutes in the past, playing at 10×,
and stops when it reaches the present.

- Recorded data is served one 10-minute window at a time from
  `/api/history/window?start=<epoch>`: the window's S3 objects plus any local
  files for it that aren't uploaded yet, so playback reaches right up to the
  last minute. Without S3, playback uses the local files only.
- The page loads windows ahead of the playback time (more at higher speeds)
  and pauses briefly while the next one loads. A busy window (all buses at
  evening peak) is about 1 MB to download; the server caches finished windows.
- Periods the recorder wasn't running show "No recorded data at this time".

#### Optimized local day files

Reading windows from S3 on demand takes 1–4 s each. For fast playback, build a
day's file once; the server then serves that day's windows from it (about
15 ms each) and only falls back to S3 for windows the file doesn't have.

```bash
uv run build_playback.py --date 2026-10-16     # or --date yesterday / today
uv run build_playback.py --city prague --date yesterday
```

`--city` (default `sydney`) picks the city from `cities.toml`; `--date` is the
city's local date. It downloads the day's recordings from S3 and writes
`DATA_DIR/<city>/playback/<date>.sqlite` (one compressed block per 10-minute window,
in the format the map loads; an evening of all buses is a few MB, a full day
roughly 50–100 MB). Windows that may still change (the last ~25 minutes) are
left out, so building `today` is safe and later windows keep coming from S3.
Rebuilding replaces the file.

On Coolify, run it inside the container, where `DATA_DIR` and the S3
variables are already set, e.g. as a **Scheduled Task** each night after
midnight local time, once per city:

```bash
python -m recorder.playback --city sydney --date yesterday
python -m recorder.playback --city prague --date yesterday
```

Bus `vehicle_id`s include the trip, so a bus starting a new trip appears as a
new vehicle.

## Static playback site (GitHub Pages)

The public site [tfnsw-playback-map](https://github.com/maxim75/tfnsw-playback-map)
replays one day from static files. Create them with `export_static.py`, which
reads the day from S3 (or from a built `DATA_DIR/<city>/playback/<date>.sqlite`)
and writes `<out>/<city>/index.json` plus one compact gzip file per 10-minute
window, and `<out>/cities.json` listing the cities exported there (data
format 2; the site's city picker reads it):

```bash
uv run export_static.py --date 2026-10-17 --out ../tfnsw-playback-map/data
uv run export_static.py --city prague --date 2026-10-17 --out ../tfnsw-playback-map/data
```

`--city` (default `sydney`) and `--date` (`YYYY-MM-DD`, `today` or
`yesterday`, the default; city local date) select the day. Only finished
windows are written (15 minutes after each ends), and that city's previous
day in the output directory is replaced; other cities' folders are kept. Then commit and push `data/` in the site repository;
its README has the full steps.

## Map in kepler.gl

`export_csv.py` downloads the recorded files of a city for a date and time range from
the bucket and combines them into one CSV for <https://kepler.gl/demo>. It uses
the `S3_*` variables from the environment or `.env`.

```bash
uv run export_csv.py --date 2026-10-16 --feed buses --route 333     # one route, whole day
uv run export_csv.py --date 2026-10-16 --from 07:00 --to 09:00 --feed sydneytrains
uv run export_csv.py --date 2026-10-16 --from 18:00 --to 18:30 --feed all
uv run export_csv.py --city prague --date 2026-10-16 --feed all
```

Options: `--city` (default `sydney`; feed names are those in `cities.toml`, and
`--feed all` means every feed of that city), `--date` (city-local date, default today), `--from`/`--to` (`HH:MM`,
`--to` exclusive, `24:00` allowed), `--feed` (repeatable, or `all`; default
the city's first feed), `--route` (route or line name such as `333`, `T2` or Prague's `B`, or the full
`route_id`; repeatable), `--max-age` (minutes, default 15: drops reports whose GPS time is
that much older than the poll; some vehicles send fixes years old), `-o` (output
file; by default it's named after the options, e.g. `buses_333_2026-10-16.csv`).

The CSV has the recorded columns plus `feed` and `time` (GPS time as
`YYYY-MM-DD HH:MM:SS`, city local). Repeated reports of the same vehicle
position are written once.

In kepler.gl: **Add Data** → drop the CSV (points are placed from `latitude`/
`longitude`) → **Filters** → add a filter on `time` and press play to animate.
Colour the layer by `route_id` or `speed` if you like. Keep the export to a
few hundred thousand rows at most: all buses for a whole day is about 2.5
million rows, too many for the browser, so pick a route or a shorter time
range.

## API limits

- **Rate:** ~5 requests/second; the recorder spaces requests 0.2 s apart.
These are TfNSW's limits and apply to Sydney; Prague and Kyiv have no daily quota
configured (it is polled at most once per second).

- **Daily quota:** 60,000 requests by default. Requests/day =
  `feeds × 86400 / interval`; the page shows the estimate and turns red above
  the quota. 10 feeds at 30 s = 28,800/day.

## Deploy to Coolify

The steps below use the **Dockerfile** build pack. Coolify's **Docker
Compose** build pack can use `compose.yaml` instead, which already sets the
volume, stop grace period and log rotation; in that case enter the variables in
Coolify, assign the domain to the `recorder` service on port 8729, and remove
the `ports:` mapping if it clashes with something else on the server.

1. **New Resource → Public/Private Repository**, pick this repo, build pack
   **Dockerfile**.
2. **Ports exposed:** `8729`; set a domain for the web page.
3. **Persistent storage:** add a volume mounted at `/data` (use a Docker
   volume, not a host bind mount, so the image's `app` user can write to it).
4. **Environment variables:** everything from the table above, e.g.

   ```
   TFNSW_API_KEY=...
   TFNSW_API_KEY_2=...        # optional second key
   ADMIN_USER=...
   ADMIN_PASSWORD=...
   S3_ENDPOINT_URL=https://nbg1.your-objectstorage.com
   S3_BUCKET=...
   S3_ACCESS_KEY_ID=...
   S3_SECRET_ACCESS_KEY=...
   ```

   Prague needs no new variables. The first start after upgrading moves the old
   Sydney folders in the `/data` volume automatically. After the first
   10-minute window, check that Prague objects appear in the bucket under
   `vehiclepos/city=prague/` and that Sydney uploads continue under
   `vehiclepos/feed=…`.

   **Upgrading from the single-city version:** stop the old container before
   the new one starts (no rolling overlap on the same `/data` volume), because
   the first start moves the old Sydney folders and recovers open files.
   **Rolling back:** after the first start the old image no longer sees
   `DATA_DIR/sydney/complete` or the new `settings.json` format. Move
   `sydney/{open,complete,playback}` back up into `DATA_DIR` and restore a flat
   settings file.

5. **Health check:** leave Coolify's own health check disabled. It runs
   inside the container with curl/wget, which the slim image does not have.
   The image's Docker `HEALTHCHECK` (Python, hits `/healthz` every 30 s)
   reports container health instead.
6. Docker's default stop timeout is 10 s, but shutdown can take up to ~28 s
   (open `/map` streams are cut after 3 s, then recorder stop up to 10 s, then
   the upload drain up to 15 s). Set the container stop timeout to 35 s if
   Coolify offers it (e.g. via custom Docker run options: `--stop-timeout 35`). Otherwise the last partial window is
   uploaded after the next start, so nothing is lost.
7. Run **one** instance only; two would record every feed of every city twice.
8. Use a long, random `ADMIN_PASSWORD` and expose the page only over the
   HTTPS domain (basic auth sends the password with every request).
9. Logs: one INFO summary line per poll cycle (feeds, vehicles, new rows,
   errors); per-feed lines are DEBUG. Docker's default `json-file` log driver
   does not rotate, so configure log rotation in Coolify/Docker if needed.

If the recorder or uploader thread dies, the process terminates itself so the
restart policy restarts the container (`/healthz` reports 500 meanwhile).
Errors on a single feed or file never stop recording; they show on the page.
