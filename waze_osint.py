#!/usr/bin/env python3
"""
Waze OSINT Tool
===============

A simple educational tool for gathering publicly available data from Waze's
live map for OSINT research purposes.

Based on research demonstrating how Waze's public reporting system can be
used to collect location data.

Author: For OSINT Education
License: MIT - Use responsibly and ethically

DISCLAIMER: This tool is for educational purposes only. Always respect
privacy laws and terms of service. Do not use for stalking, harassment,
or any illegal activities.

API ENDPOINT (Working as of Jan 2025):
    https://www.waze.com/live-map/api/georss

    Key parameters:
    - top, bottom, left, right: Bounding box coordinates
    - env: Region ('na' for North America, 'row' for Rest of World, 'il' for Israel)
    - types: Data types to fetch ('alerts,traffic,users')
"""

import requests
import json
import time
import csv
from datetime import datetime
from dataclasses import dataclass
from typing import List, Optional, Dict, Any


# ==============================================================================
# CONFIGURATION
# ==============================================================================

# Working API endpoint
WAZE_API_URL = "https://www.waze.com/live-map/api/georss"

# Region codes
REGIONS = {
    "na": "North America",
    "row": "Rest of World (Europe, Asia, etc.)",
    "il": "Israel",
}

# Request headers (mimic browser)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.waze.com/live-map/directions",
}

# Report type codes
REPORT_TYPES = {
    "POLICE": "Police/Speed trap",
    "POLICE_VISIBLE": "Police visible",
    "POLICE_HIDING": "Police hidden",
    "ACCIDENT": "Accident",
    "ACCIDENT_MAJOR": "Major accident",
    "ACCIDENT_MINOR": "Minor accident",
    "JAM": "Traffic jam",
    "JAM_HEAVY_TRAFFIC": "Heavy traffic",
    "JAM_MODERATE_TRAFFIC": "Moderate traffic",
    "JAM_LIGHT_TRAFFIC": "Light traffic",
    "JAM_STAND_STILL_TRAFFIC": "Standstill traffic",
    "HAZARD": "Road hazard",
    "HAZARD_ON_ROAD": "Hazard on road",
    "HAZARD_ON_ROAD_POT_HOLE": "Pothole",
    "HAZARD_ON_ROAD_OBJECT": "Object on road",
    "HAZARD_ON_SHOULDER": "Hazard on shoulder",
    "HAZARD_WEATHER": "Weather hazard",
    "ROAD_CLOSED": "Road closed",
    "ROAD_CLOSED_CONSTRUCTION": "Construction",
    "ROAD_CLOSED_EVENT": "Event closure",
}


# ==============================================================================
# DATA CLASSES
# ==============================================================================

@dataclass
class WazeAlert:
    """Represents a single Waze alert/report."""
    alert_type: str
    subtype: Optional[str]
    latitude: float
    longitude: float
    timestamp: datetime
    city: Optional[str]
    street: Optional[str]
    country: str
    reliability: int
    confidence: int
    uuid: str
    thumbs_up: int = 0
    report_rating: int = 0

    def to_dict(self) -> dict:
        """Convert to dictionary for export."""
        return {
            "type": self.alert_type,
            "subtype": self.subtype,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "timestamp": self.timestamp.isoformat() if self.timestamp else "",
            "city": self.city,
            "street": self.street,
            "country": self.country,
            "reliability": self.reliability,
            "confidence": self.confidence,
            "uuid": self.uuid,
            "thumbs_up": self.thumbs_up,
            "report_rating": self.report_rating,
        }

    @property
    def type_description(self) -> str:
        """Get human-readable type description."""
        return REPORT_TYPES.get(self.alert_type, self.alert_type)


@dataclass
class BoundingBox:
    """Geographic bounding box for queries."""
    south: float  # bottom latitude
    north: float  # top latitude
    west: float   # left longitude
    east: float   # right longitude

    def __str__(self):
        return f"({self.south:.4f}, {self.west:.4f}) to ({self.north:.4f}, {self.east:.4f})"

    @classmethod
    def from_center(cls, lat: float, lon: float, delta: float = 0.02):
        """Create bounding box from center point."""
        return cls(
            south=lat - delta,
            north=lat + delta,
            west=lon - delta,
            east=lon + delta,
        )


# ==============================================================================
# CORE API FUNCTIONS
# ==============================================================================

def query_waze(bbox: BoundingBox, region: str = "na") -> dict:
    """
    Query the Waze live map API for alerts in a geographic area.

    Args:
        bbox: Geographic bounding box to search
        region: API region code ('na', 'row', or 'il')

    Returns:
        Raw JSON response from Waze API

    Example:
        >>> bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.03)
        >>> data = query_waze(bbox, region="na")
        >>> print(f"Found {len(data.get('alerts', []))} alerts")
    """
    params = {
        "top": bbox.north,
        "bottom": bbox.south,
        "left": bbox.west,
        "right": bbox.east,
        "env": region,
        "types": "alerts,traffic,users",
    }

    try:
        response = requests.get(
            WAZE_API_URL,
            params=params,
            headers=HEADERS,
            timeout=30
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as e:
        print(f"[ERROR] API request failed: {e}")
        return {}


def parse_alerts(data: dict) -> List[WazeAlert]:
    """
    Parse raw API response into WazeAlert objects.

    Args:
        data: Raw JSON response from query_waze()

    Returns:
        List of parsed WazeAlert objects
    """
    alerts = []

    for alert in data.get("alerts", []):
        try:
            # Extract location
            location = alert.get("location", {})
            latitude = location.get("y", 0)
            longitude = location.get("x", 0)

            # Extract timestamp
            pub_millis = alert.get("pubMillis", 0)
            timestamp = datetime.fromtimestamp(pub_millis / 1000) if pub_millis else None

            parsed = WazeAlert(
                alert_type=alert.get("type", "UNKNOWN"),
                subtype=alert.get("subtype"),
                latitude=latitude,
                longitude=longitude,
                timestamp=timestamp,
                city=alert.get("city"),
                street=alert.get("street"),
                country=alert.get("country", ""),
                reliability=alert.get("reliability", 0),
                confidence=alert.get("confidence", 0),
                uuid=alert.get("uuid", ""),
                thumbs_up=alert.get("nThumbsUp", 0),
                report_rating=alert.get("reportRating", 0),
            )
            alerts.append(parsed)

        except Exception as e:
            print(f"[WARNING] Failed to parse alert: {e}")
            continue

    return alerts


def create_grid(bbox: BoundingBox, rows: int, cols: int) -> List[BoundingBox]:
    """
    Divide a bounding box into smaller grid cells.

    Waze caps results at ~200 alerts per query. For complete coverage
    of large areas, divide into smaller cells and query each.

    Args:
        bbox: Large bounding box to divide
        rows: Number of rows in grid
        cols: Number of columns in grid

    Returns:
        List of smaller BoundingBox cells
    """
    lat_step = (bbox.north - bbox.south) / rows
    lon_step = (bbox.east - bbox.west) / cols

    cells = []
    for row in range(rows):
        for col in range(cols):
            cell = BoundingBox(
                south=bbox.south + (row * lat_step),
                north=bbox.south + ((row + 1) * lat_step),
                west=bbox.west + (col * lon_step),
                east=bbox.west + ((col + 1) * lon_step),
            )
            cells.append(cell)

    return cells


def scan_area(bbox: BoundingBox, region: str = "na",
              grid_size: int = 1, delay: float = 1.0) -> List[WazeAlert]:
    """
    Scan an area for Waze alerts, optionally using a grid for larger areas.

    Args:
        bbox: Area to scan
        region: API region code
        grid_size: Grid dimensions (1 = single query, 3 = 3x3 grid, etc.)
        delay: Seconds between API calls (be nice to servers)

    Returns:
        List of all unique alerts found
    """
    all_alerts = []
    seen_uuids = set()

    if grid_size <= 1:
        cells = [bbox]
    else:
        cells = create_grid(bbox, grid_size, grid_size)

    total = len(cells)
    print(f"[INFO] Scanning {total} cell(s)...")

    for i, cell in enumerate(cells, 1):
        print(f"[{i}/{total}] Querying: {cell}")

        data = query_waze(cell, region)
        alerts = parse_alerts(data)

        # Deduplicate by UUID
        new_count = 0
        for alert in alerts:
            if alert.uuid not in seen_uuids:
                seen_uuids.add(alert.uuid)
                all_alerts.append(alert)
                new_count += 1

        print(f"         Found {len(alerts)} alerts ({new_count} new)")

        if i < total and delay > 0:
            time.sleep(delay)

    return all_alerts


# ==============================================================================
# ANALYSIS FUNCTIONS
# ==============================================================================

def filter_by_type(alerts: List[WazeAlert], alert_type: str) -> List[WazeAlert]:
    """Filter alerts by type (e.g., 'POLICE', 'ACCIDENT')."""
    return [a for a in alerts if alert_type.upper() in a.alert_type.upper()]


def get_type_counts(alerts: List[WazeAlert]) -> Dict[str, int]:
    """Get count of alerts by type."""
    counts = {}
    for alert in alerts:
        key = alert.alert_type
        if alert.subtype:
            key = f"{alert.alert_type}/{alert.subtype}"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: x[1], reverse=True))


def cluster_by_location(alerts: List[WazeAlert],
                        precision: int = 3) -> Dict[str, List[WazeAlert]]:
    """
    Cluster alerts by approximate location.

    Args:
        alerts: List of alerts
        precision: Decimal places for coordinates (3 = ~100m accuracy)

    Returns:
        Dictionary mapping location key to list of alerts at that location
    """
    clusters = {}
    for alert in alerts:
        key = f"{round(alert.latitude, precision)},{round(alert.longitude, precision)}"
        if key not in clusters:
            clusters[key] = []
        clusters[key].append(alert)
    return clusters


def get_hotspots(alerts: List[WazeAlert], min_count: int = 3) -> List[tuple]:
    """
    Find geographic hotspots with multiple alerts.

    Returns:
        List of (location_key, count, alerts) tuples sorted by count
    """
    clusters = cluster_by_location(alerts)
    hotspots = [
        (loc, len(alerts_list), alerts_list)
        for loc, alerts_list in clusters.items()
        if len(alerts_list) >= min_count
    ]
    return sorted(hotspots, key=lambda x: x[1], reverse=True)


# ==============================================================================
# EXPORT FUNCTIONS
# ==============================================================================

def export_to_json(alerts: List[WazeAlert], filename: str) -> None:
    """Export alerts to JSON file."""
    data = [a.to_dict() for a in alerts]
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"[INFO] Exported {len(alerts)} alerts to {filename}")


def export_to_csv(alerts: List[WazeAlert], filename: str) -> None:
    """Export alerts to CSV file."""
    if not alerts:
        print("[WARNING] No alerts to export")
        return

    fieldnames = list(alerts[0].to_dict().keys())
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for alert in alerts:
            writer.writerow(alert.to_dict())
    print(f"[INFO] Exported {len(alerts)} alerts to {filename}")


def export_to_kml(alerts: List[WazeAlert], filename: str) -> None:
    """Export alerts to KML for Google Earth."""
    kml_header = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
    <name>Waze Alerts</name>
"""
    kml_footer = """</Document>
</kml>"""

    placemarks = []
    for alert in alerts:
        desc = f"Type: {alert.type_description}"
        if alert.street:
            desc += f"\\nStreet: {alert.street}"
        if alert.timestamp:
            desc += f"\\nTime: {alert.timestamp}"

        placemark = f"""    <Placemark>
        <name>{alert.alert_type}</name>
        <description>{desc}</description>
        <Point>
            <coordinates>{alert.longitude},{alert.latitude},0</coordinates>
        </Point>
    </Placemark>"""
        placemarks.append(placemark)

    with open(filename, "w", encoding="utf-8") as f:
        f.write(kml_header + "\n".join(placemarks) + "\n" + kml_footer)
    print(f"[INFO] Exported {len(alerts)} alerts to {filename}")


# ==============================================================================
# DEMO
# ==============================================================================

def demo():
    """Run a demonstration of the working Waze API."""
    print("""
    +----------------------------------------------------------+
    |           WAZE OSINT TOOL - Live API Demo                |
    +----------------------------------------------------------+
    """)

    # Test different cities
    cities = [
        ("New York City", 40.7128, -74.006, "na"),
        ("Los Angeles", 34.0522, -118.2437, "na"),
        ("London", 51.5074, -0.1278, "row"),
        ("Tel Aviv", 32.0853, 34.7818, "il"),
    ]

    for city, lat, lon, region in cities:
        print(f"\n{'='*50}")
        print(f"Querying: {city} (region: {region})")
        print('='*50)

        # Create bounding box around city center
        bbox = BoundingBox.from_center(lat, lon, delta=0.05)

        # Query the API
        data = query_waze(bbox, region=region)
        alerts = parse_alerts(data)

        print(f"\nFound {len(alerts)} alerts")

        # Get type breakdown
        type_counts = get_type_counts(alerts)
        print("\nAlert types:")
        for alert_type, count in list(type_counts.items())[:5]:
            print(f"  {alert_type}: {count}")

        # Show sample alerts
        police = filter_by_type(alerts, "POLICE")
        if police:
            print(f"\nPolice reports ({len(police)}):")
            for p in police[:3]:
                # Handle unicode characters for Windows console
                street = (p.street or 'Unknown street').encode('ascii', 'replace').decode()
                city = (p.city or '').encode('ascii', 'replace').decode()
                print(f"  - {street}, {city}")
                print(f"    Type: {p.subtype or p.alert_type}")
                print(f"    Thumbs up: {p.thumbs_up}")

    # Export NYC data as example
    print("\n" + "="*50)
    print("Exporting NYC data...")
    print("="*50)

    bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)
    data = query_waze(bbox, region="na")
    alerts = parse_alerts(data)

    export_to_json(alerts, "waze_alerts.json")
    export_to_csv(alerts, "waze_alerts.csv")
    export_to_kml(alerts, "waze_alerts.kml")

    print("\n" + "="*50)
    print("Demo complete!")
    print("\nUsage:")
    print("  from waze_osint import query_waze, parse_alerts, BoundingBox")
    print("  bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)")
    print("  data = query_waze(bbox, region='na')")
    print("  alerts = parse_alerts(data)")
    print("="*50)


if __name__ == "__main__":
    demo()
