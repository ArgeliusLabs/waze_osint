# Waze OSINT Tool

A small, educational Python tool for gathering publicly available data from
Waze's live map for OSINT (Open Source Intelligence) research.

> **Scope / ethics note.** This tool reads Waze's own public live-map feed. It
> does **not** attempt to defeat, bypass, or weaken Google's bot protection —
> it mints request tokens the same way the real web app does, from a **real,
> visible browser session** you control. Headless operation is intentionally
> not supported (see [reCAPTCHA token requirement](#recaptcha-token-requirement)).

## Working API (as of December 2026)

```
https://www.waze.com/live-map/api/georss
```

**Key parameters:**
- `top`, `bottom`, `left`, `right`: bounding-box coordinates
- `env`: region code (**required**)
  - `na` = North America
  - `row` = Rest of World (Europe, Asia, etc.)
  - `il` = Israel
- `types`: data types, e.g. `alerts,traffic` (default). `users` may be appended,
  but Waze has stripped reporter identity from the public response — see
  [What data is available](#what-data-is-available).

---

## Requirements

| For | You need |
|-----|----------|
| The HTTP client | Python 3.10+ and `requests` (`pip install -r requirements.txt`) |
| **Automatic tokens** (recommended) | Google Chrome or Chromium **and** Node.js ≥ 21 |
| **Manual tokens** (headless hosts, containers) | A `--token-file` or `--token-cmd` you supply |

Environment overrides:
- `WAZE_CHROME_PATH` — path to the Chrome/Chromium binary
- `WAZE_NODE_BIN` — path to the Node.js binary

---

## Quick Start

```bash
pip install -r requirements.txt

# Multi-city demo (opens a small Chrome window to mint tokens)
python waze_osint.py

# Targeted scan around a point, writing exports to ./out
python waze_osint.py --lat 40.7128 --lon -74.006 --delta 0.05 \
    --region na --grid 3 --delay 1.0 --out-dir ./out
```

### As a library

```python
from waze_osint import query_waze, parse_alerts, BoundingBox

bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)
data = query_waze(bbox, region="na")      # mints a fresh token per request
alerts = parse_alerts(data)

print(f"Found {len(alerts)} alerts")
for a in alerts[:5]:
    print(f"  {a.alert_type}: {a.street}, {a.city}")
```

---

## reCAPTCHA token requirement

As of late 2025 / 2026 the live-map API path sits behind Google's edge, which
rejects requests that look automated with a short HTML `403 Forbidden`
(`via: 1.1 google`). The real web app passes because, before every API call, it
executes an invisible reCAPTCHA Enterprise check and sends the result in an
`X-Recaptcha-Token` header. Tokens are single-use and valid ~2 minutes, and
Google scores where they were generated.

This tool replicates **only** the legitimate web-app behavior:

- **Automatic path:** a tiny embedded Node.js helper launches a real, visible
  Chrome window on `waze.com/live-map` and mints one fresh token per request
  from that page's own context. Requires Chrome/Chromium + Node ≥ 21.
- **Manual path:** on a host with no browser (e.g. a headless container), supply
  your own fresh token per request via `--token-file FILE` (re-read each call)
  or `--token-cmd CMD` (stdout read each call).
- **No token:** requests still go out, but usually hit the 403 wall; the tool
  prints a clear hint.

**Headless browser token minting is not supported**, by design. Tokens minted
in headless Chrome are scored and rejected by Google, and this tool does not try
to work around that. If you need a headless/containerized data feed, use a
`--token-cmd`/`--token-file` source you operate, or pursue an official data
feed (e.g. Waze for Cities) instead.

---

## What data is available

| Field | Description |
|-------|-------------|
| `type` | POLICE, ACCIDENT, JAM, HAZARD, ROAD_CLOSED |
| `subtype` | more specific (POLICE_HIDING, JAM_HEAVY_TRAFFIC, …) |
| `latitude` / `longitude` | GPS coordinates (`y` / `x` at the source) |
| `timestamp` | report time, emitted as an **ISO 8601 UTC** value (e.g. `2026-12-05T16:00:00+00:00`) |
| `city` / `street` | place names |
| `country` | country code |
| `reliability` / `confidence` | source scores |
| `thumbs_up` | number of confirmations |

**Privacy:** Waze has removed reporter identity (`reportBy`) from the public
response. The tool keeps the field for forward-compatibility, but in practice it
is empty — no usernames are collected, only location/type/timing.

**Coordinate handling:** alerts that arrive with no usable location are skipped
rather than emitted as a phantom `(0, 0)` point.

---

## Region codes

| Code | Coverage |
|------|----------|
| `na` | North America (USA, Canada, Mexico) |
| `row` | Rest of World (Europe, Asia, Africa, Oceania, South America) |
| `il` | Israel |

---

## CLI reference

| Flag | Default | Meaning |
|------|---------|---------|
| `--lat`, `--lon` | — | center of the search; omit **both** to run the demo |
| `--delta` | `0.05` | half-size of the square around the center (degrees) |
| `--region` | `na` | `na`, `row`, or `il` |
| `--types` | `alerts,traffic` | comma list of data types |
| `--grid` | `1` | NxN subdivision for large areas (see the 200 cap) |
| `--delay` | `1.0` | seconds between API calls |
| `--out-dir` | `.` | directory for `waze_alerts.{json,csv,kml}` |
| `--token-file` | — | file holding a fresh token, re-read per request |
| `--token-cmd` | — | shell command printing a fresh token per request |

---

## API functions

### Core

| Function | Description |
|----------|-------------|
| `query_waze(bbox, region, types, ...)` | query the API for one bounding box (retries with backoff) |
| `parse_alerts(data)` | parse raw JSON into `WazeAlert` objects (skips no-coordinate alerts) |
| `scan_area(bbox, region, types, grid_size, delay)` | scan a large area via grid, de-duplicated |
| `create_grid(bbox, rows, cols)` | divide a bounding box into cells |

### Analysis

| Function | Description |
|----------|-------------|
| `filter_by_type(alerts, type)` | filter by type **family** by prefix — `POLICE` matches `POLICE_VISIBLE`, but `ROAD` does **not** match `HAZARD_ON_ROAD` |
| `get_type_counts(alerts)` | count alerts by type |
| `cluster_by_location(alerts, precision)` | group by rounded location |
| `get_hotspots(alerts, min_count)` | find locations with many alerts |

### Export

| Function | Description |
|----------|-------------|
| `export_to_json(alerts, filename)` | JSON |
| `export_to_csv(alerts, filename)` | CSV |
| `export_to_kml(alerts, filename)` | KML for Google Earth (all fields XML-escaped) |

---

## The ~200-alert cap

Waze caps responses at roughly 200 alerts per query. For full coverage of a
large area, subdivide it and query each cell:

1. divide the area into grid cells (`--grid N` or `create_grid`)
2. query each cell
3. combine and de-duplicate (by API `id`, with a coordinate/time fallback)

`scan_area()` does all of this for you.

---

## Ethical use

**Acceptable:** academic traffic research, security-awareness work,
understanding crowdsourced collection, and authorized assessments on data you
are permitted to collect.

**Not acceptable:** stalking or harassment, evading law enforcement, or any
illegal activity. The tool does not collect personal identity and will not be
extended to bypass a provider's bot protections.

---

## Technical notes

- API responses are JSON; coordinates use `x` = longitude, `y` = latitude.
- Source timestamps are epoch **milliseconds**; the tool converts them to
  aware **UTC** datetimes, so exports are comparable regardless of the host or
  container timezone.
- `query_waze` retries up to 3 times with backoff on 403/5xx/network errors and
  treats a `200` with a non-JSON body as retryable.
- Be respectful: keep a delay between requests.

---

## Files

| File | Description |
|------|-------------|
| `waze_osint.py` | the tool (Python HTTP client + embedded Node token helper) |
| `requirements.txt` | Python dependencies |
| `README.md` | this file |

---

## Disclaimer

This tool is for **educational and authorized research purposes only**. Use
responsibly and ethically. The authors assume no responsibility for misuse.

---

## License

MIT License
