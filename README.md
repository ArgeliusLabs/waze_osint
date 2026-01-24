# Waze OSINT Tool

A simple, educational Python tool for gathering publicly available data from Waze's live map for OSINT (Open Source Intelligence) research purposes.

## WORKING API (January 2025)

This tool uses the **working** Waze live map API endpoint:

```
https://www.waze.com/live-map/api/georss
```

**Key parameters:**
- `top`, `bottom`, `left`, `right`: Bounding box coordinates
- `env`: Region code (**critical!**)
  - `na` = North America
  - `row` = Rest of World (Europe, Asia, etc.)
  - `il` = Israel
- `types`: Data types (`alerts,traffic,users`)

---

## Quick Start

```bash
# Install dependencies
pip install requests

# Run the demo
python waze_osint.py
```

### Basic Usage

```python
from waze_osint import query_waze, parse_alerts, BoundingBox

# Create a bounding box around NYC
bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)

# Query the API (use 'na' for North America)
data = query_waze(bbox, region="na")

# Parse the alerts
alerts = parse_alerts(data)

print(f"Found {len(alerts)} alerts")
for alert in alerts[:5]:
    print(f"  {alert.alert_type}: {alert.street}, {alert.city}")
```

---

## What Data Is Available

The API returns:

| Field | Description |
|-------|-------------|
| `type` | POLICE, ACCIDENT, JAM, HAZARD, ROAD_CLOSED |
| `subtype` | More specific type (POLICE_HIDING, JAM_HEAVY_TRAFFIC, etc.) |
| `latitude/longitude` | GPS coordinates |
| `timestamp` | When the report was submitted |
| `city` | City name |
| `street` | Street name |
| `country` | Country code |
| `reliability` | Reliability score (0-10) |
| `thumbs_up` | Number of confirmations |

**Note:** Waze appears to have removed usernames (`reportBy`) from the public API response for privacy reasons. Location and timing data is still available.

---

## Region Codes

| Code | Coverage |
|------|----------|
| `na` | North America (USA, Canada, Mexico) |
| `row` | Rest of World (Europe, Asia, Africa, Oceania, South America) |
| `il` | Israel |

---

## Examples

### Query a Specific City

```python
from waze_osint import query_waze, parse_alerts, BoundingBox

# London
bbox = BoundingBox.from_center(51.5074, -0.1278, delta=0.05)
data = query_waze(bbox, region="row")  # 'row' for Europe
alerts = parse_alerts(data)
```

### Find Police Reports

```python
from waze_osint import query_waze, parse_alerts, BoundingBox, filter_by_type

bbox = BoundingBox.from_center(34.0522, -118.2437, delta=0.1)  # LA
data = query_waze(bbox, region="na")
alerts = parse_alerts(data)

police = filter_by_type(alerts, "POLICE")
print(f"Found {len(police)} police reports")
```

### Scan a Large Area with Grid

```python
from waze_osint import scan_area, BoundingBox

# Larger LA area
bbox = BoundingBox(
    south=33.9,
    north=34.2,
    west=-118.5,
    east=-118.1
)

# Use 3x3 grid for better coverage (9 API calls)
alerts = scan_area(bbox, region="na", grid_size=3, delay=1.0)
print(f"Total alerts: {len(alerts)}")
```

### Export Data

```python
from waze_osint import query_waze, parse_alerts, BoundingBox
from waze_osint import export_to_json, export_to_csv, export_to_kml

bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)
data = query_waze(bbox, region="na")
alerts = parse_alerts(data)

export_to_json(alerts, "alerts.json")
export_to_csv(alerts, "alerts.csv")
export_to_kml(alerts, "alerts.kml")  # For Google Earth
```

### Find Hotspots

```python
from waze_osint import query_waze, parse_alerts, BoundingBox, get_hotspots

bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.1)
data = query_waze(bbox, region="na")
alerts = parse_alerts(data)

hotspots = get_hotspots(alerts, min_count=3)
for location, count, _ in hotspots[:10]:
    print(f"{location}: {count} alerts")
```

---

## API Functions

### Core Functions

| Function | Description |
|----------|-------------|
| `query_waze(bbox, region)` | Query the API for a bounding box |
| `parse_alerts(data)` | Parse raw JSON into WazeAlert objects |
| `scan_area(bbox, region, grid_size, delay)` | Scan large area using grid |
| `create_grid(bbox, rows, cols)` | Divide bounding box into cells |

### Analysis Functions

| Function | Description |
|----------|-------------|
| `filter_by_type(alerts, type)` | Filter by alert type |
| `get_type_counts(alerts)` | Count alerts by type |
| `cluster_by_location(alerts, precision)` | Group by location |
| `get_hotspots(alerts, min_count)` | Find busy locations |

### Export Functions

| Function | Description |
|----------|-------------|
| `export_to_json(alerts, filename)` | Export to JSON |
| `export_to_csv(alerts, filename)` | Export to CSV |
| `export_to_kml(alerts, filename)` | Export to KML (Google Earth) |

---

## The 200 Alert Cap

Waze limits API responses to approximately 200 alerts per query. For complete coverage of large areas:

1. Divide the area into smaller grid cells
2. Query each cell separately
3. Combine and deduplicate results

The `scan_area()` function handles this automatically.

---

## Ethical Use

### Acceptable Uses

- Academic research on traffic patterns
- Security awareness training
- Understanding crowdsourced data collection
- Authorized security assessments

### NOT Acceptable

- Stalking or harassment
- Evading law enforcement
- Any illegal activities

---

## Technical Notes

- API responses are JSON
- Timestamps are in milliseconds since epoch
- Coordinates use `x` for longitude, `y` for latitude
- Rate limit: Be respectful, add delays between requests

---

## Files

| File | Description |
|------|-------------|
| `waze_osint.py` | Main tool |
| `README.md` | This file |
| `requirements.txt` | Dependencies |

---

## Disclaimer

This tool is for **educational purposes only**. Use responsibly and ethically. The authors assume no responsibility for misuse.

---

## License

MIT License
