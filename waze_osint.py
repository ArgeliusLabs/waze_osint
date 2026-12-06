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

API ENDPOINT (Working as of Dec 2026):
    https://www.waze.com/live-map/api/georss

    Key parameters:
    - top, bottom, left, right: Bounding box coordinates
    - env: Region ('na' for North America, 'row' for Rest of World, 'il' for Israel)
    - types: Data types to fetch ('alerts,traffic', optionally ',users')

THE 403 WALL (and how this tool gets around it)
-----------------------------------------------
Waze is a Google property. As of late 2025/early 2026 the live-map API path
is fronted by Google's edge and rejects requests with a bare 134-byte HTML
"403 Forbidden" page (via: 1.1 google) when they look like bots. The web app
itself passes because it does two things we must replicate:

  1. It loads reCAPTCHA Enterprise (invisible mode) on the live-map page
     with Waze's public site key, and
  2. before EVERY /live-map/api/* request it calls
         grecaptcha.enterprise.execute(SITE_KEY, {action: "api"})
     and sends the result in an `X-Recaptcha-Token` header.

Tokens are single-use (the app mints a fresh one per request) and valid for
~2 minutes. Google also scores where the token was generated: tokens minted
in *headless* Chrome get rejected, tokens from a normal (headed) browser
session pass. This tool therefore:

  * spawns a small real Chrome window pointed at waze.com/live-map using a
    tiny embedded Node.js CDP helper (Node >= 21 built-in WebSocket, no npm
    packages needed), and
  * mints one fresh token per API request from that live page context.

Requirements for the automatic path:
  - Google Chrome / Chromium installed (override with WAZE_CHROME_PATH)
  - Node.js >= 21 (override binary with WAZE_NODE_BIN)

No Node/Chrome available? Supply tokens yourself and the tool will use them:
  --token-file FILE   file containing a fresh token, re-read for every request
  --token-cmd CMD     shell command printed to stdout, run per request
(e.g. driven from your own browser automation or Playwright script.)

With neither available, requests go out un-tokened; they still work from
some networks but usually get the 403 wall and you'll see a clear hint.
"""

import argparse
import atexit
import csv
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import requests

# ==============================================================================
# CONFIGURATION
# ==============================================================================

# Working API endpoint (same one the waze.com/live-map web app calls)
WAZE_API_URL = "https://www.waze.com/live-map/api/georss"

# Page that hosts the reCAPTCHA Enterprise widget for the live map. The token
# MUST be minted from this origin's page context to match how the real app does it.
LIVE_MAP_PAGE = "https://www.waze.com/live-map"

# Public reCAPTCHA Enterprise site key used by Waze Live Map (from their page).
RECAPTCHA_SITE_KEY = "6Lf4WdUqAAAAAEUYUvzyLYIkO3PoFAqi8ZHGiDLW"

# Region codes
REGIONS = {
    "na": "North America",
    "row": "Rest of World (Europe, Asia, etc.)",
    "il": "Israel",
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

# Request header template. {ua_major} is filled with the local Chrome major
# version so the HTTP client matches the browser that minted the token.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 ({platform_token} Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/{ua_major}.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": LIVE_MAP_PAGE,
    "sec-ch-ua": '"Chromium";v="{ua_major}", "Not.A/Brand";v="24", "Google Chrome";v="{ua_major}"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": "{platform_token}",
}

# Retry policy for edge flakiness / 403s on a bad token attempt
MAX_ATTEMPTS = 3
RETRY_BACKOFF_S = (1.0, 2.5)


class WazeApiError(RuntimeError):
    """Raised when the Waze API keeps failing after retries."""


def _chrome_candidates() -> str | None:
    env = os.environ.get("WAZE_CHROME_PATH")
    cands = []
    if env:
        cands.append(env)
    if sys.platform == "darwin":
        cands += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    elif sys.platform.startswith("linux"):
        cands += [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
        ]
    else:  # windows
        for pf in (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        ):
            cands.append(
                os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe")
            )
    for c in cands:
        if c and os.path.exists(c):
            return c
    # fall back to PATH lookup
    for name in ("google-chrome", "chromium-browser", "chromium"):
        p = shutil.which(name)
        if p:
            return p
    return None


# ==============================================================================
# EMBEDDED NODE.CDP HELPER (minting reCAPTCHA Enterprise tokens from a live page)
# ==============================================================================

_NODE_HELPER_TEMPLATE = r"""
// Waze OSINT - recaptcha token helper.
// Spawns headed Chrome with CDP, loads the Waze live-map page and mints
// fresh reCAPTCHA Enterprise invisible tokens on demand via stdio (JSON lines).
import { spawn } from "node:child_process";
import fs from "node:fs";

const argv = process.argv.slice(2);
function arg(name) { const i = argv.indexOf("--" + name); return i >= 0 ? argv[i + 1] : null; }
const PORT = Number(arg("port"));
const PROFILE = arg("profile");
const CHROME = arg("chrome");
const PAGE_URL = arg("url") || "https://www.waze.com/live-map";
const SITE_KEY = arg("key") || "";

function fail(msg) { process.stdout.write(JSON.stringify({ ready: false, error: msg }) + "\n"); process.exit(1); }

// --- free port check is done by python; chrome must come up on PORT quickly
let chrome;
try {
  chrome = spawn(CHROME, [
    "--remote-debugging-port=" + PORT,
    "--user-data-dir=" + PROFILE,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-session-crashed-bubble",
    "--window-size=900,640",
    "about:blank"
  ], { stdio: ["ignore", "pipe", "pipe"] });
} catch (e) { fail("failed to spawn chrome: " + e.message); }

chrome.stderr.on("data", () => {}); // keep quiet; surface only hard failures via CDP errors

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

async function httpJSON(url, opts) { const r = await fetch(url, opts || {}); return r.json(); }

// wait for the DevTools HTTP endpoint
let targets = null;
for (let i = 0; i < 100; i++) {
  try { targets = await httpJSON("http://127.0.0.1:" + PORT + "/json"); break; }
  catch {}
  if (chrome.exitCode !== null) fail("chrome exited early with code " + chrome.exitCode);
  await sleep(300);
}
if (!targets) fail("Chrome DevTools endpoint never came up on port " + PORT);

// open a fresh tab for the live map page
let page = null;
try {
  const r = await fetch("http://127.0.0.1:" + PORT + "/json/new?about:blank", { method: "PUT" });
  if (r.ok) page = await r.json();
} catch {}
if (!page) page = targets.find(t => t.type === "page");
if (!page || !page.webSocketDebuggerUrl) fail("no browser page target found");

// --- minimal CDP client over the built-in WebSocket (Node >= 21)
const ws = new WebSocket(page.webSocketDebuggerUrl);
let idc = 0; const pending = new Map(); let dialogHandler = null;
function send(method, params = {}) {
  return new Promise((res, rej) => {
    const id = ++idc;
    pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
    setTimeout(() => { if (pending.has(id)) { pending.delete(id); rej(new Error("CDP timeout: " + method)); } }, 25000);
  });
}
ws.onmessage = (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const p = pending.get(m.id);
    pending.delete(m.id);
    m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result);
  } else if (m.method === "Page.javascriptDialogOpening" && dialogHandler) {
    send("Page.handleJavaScriptDialog", { accept: true }).catch(() => {});
  }
};

try {
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error("ws error")); });
} catch (e) { fail("could not open CDP websocket: " + e.message); }

await send("Page.enable").catch(() => {});
await send("Runtime.enable").catch(() => {});

// report chrome version so the python side can match User-Agent / sec-ch-ua
let chromeVersion = "";
try { chromeVersion = (await httpJSON("http://127.0.0.1:" + PORT + "/json/version")).Browser || ""; } catch {}

async function evalJS(expression) {
  return send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
}

// navigate to the live map and wait until grecaptcha.enterprise is ready
try {
  const nav = send("Page.navigate", { url: PAGE_URL }).catch(() => {});
  for (let i = 0; i < 90; i++) {
    await sleep(500);
    let ready = false;
    try {
      const r = await evalJS("(window.grecaptcha && window.grecaptcha.enterprise) ? 'yes' : 'no'");
      ready = r.result && r.result.value === "yes";
    } catch {}
    if (ready) break;
  }
  await nav;
} catch (e) { fail("page load failed: " + e.message); }

// quick sanity check that the widget can actually produce a token here
let warmup = "";
try {
  const r = await evalJS(`window.grecaptcha.enterprise.execute(${JSON.stringify(SITE_KEY)}, {action:"warmup"})`);
  warmup = (r.result && r.result.value) || "";
} catch {}

process.stdout.write(JSON.stringify({ ready: true, chromeVersion, warmupOk: !!warmup }) + "\n");

// --- token request loop (one JSON object per line on stdin)
let closing = false;
function cleanup(code) {
  if (closing) return;
  closing = true;
  try { ws.close(); } catch {}
  try { chrome.kill("SIGTERM"); } catch {}
  setTimeout(() => process.exit(code), 500).unref();
}

process.stdin.on("data", (chunk) => {
  for (const line of chunk.toString().split("\n")) {
    const t = line.trim();
    if (!t) continue;
    let req; try { req = JSON.parse(t); } catch { continue; }
    if (req.op === "shutdown") { cleanup(0); return; }
    if (req.op === "token") {
      (async () => {
        for (let i = 0; i < 4; i++) {
          try {
            const r = await evalJS(`window.grecaptcha.enterprise.execute(${JSON.stringify(SITE_KEY)}, {action:"api"})`);
            const token = r.result && r.result.value;
            if (token) { process.stdout.write(JSON.stringify({ ok: true, token }) + "\n"); return; }
          } catch (e) {}
          await sleep(300);
        }
        process.stdout.write(JSON.stringify({ ok: false, error: "grecaptcha.enterprise.execute returned empty" }) + "\n");
      })();
    }
  }
});

process.stdin.on("end", () => cleanup(0));
process.on("SIGINT", () => cleanup(0));
process.on("SIGTERM", () => cleanup(0));
""".strip()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RecaptchaTokenProvider:
    """Long-lived helper that mints fresh reCAPTCHA Enterprise tokens from a
    real (headed) Chrome session pointed at the Waze live map page.

    Usage:
        provider = get_token_provider()          # None if unavailable
        token = provider.get_token()             # ~0.3s once warmed up
        provider.close()                          # or let atexit handle it
    """

    def __init__(self, node_bin: str | None = None, chrome_path: str | None = None):
        self.node_bin = (
            node_bin or os.environ.get("WAZE_NODE_BIN") or shutil.which("node")
        )
        if not self.node_bin:
            raise RuntimeError(
                "Node.js (>= 21) not found on PATH; set WAZE_NODE_BIN to override."
            )
        chrome = chrome_path or _chrome_candidates()
        if not chrome:
            raise RuntimeError(
                "Google Chrome/Chromium not found; install it or set WAZE_CHROME_PATH."
            )
        self.chrome_path = chrome
        self._proc: subprocess.Popen | None = None
        self._helper_file: str | None = None
        self.profile_dir: str | None = None
        self.chrome_version: str = ""

    # -- lifecycle -----------------------------------------------------------

    def _spawn(self) -> None:
        port = _free_port()
        self.profile_dir = tempfile.mkdtemp(prefix="waze_recaptcha_")
        helper_path = os.path.join(self.profile_dir, "waze_token_helper.mjs")
        with open(helper_path, "w", encoding="utf-8") as f:
            f.write(_NODE_HELPER_TEMPLATE)

        self._proc = subprocess.Popen(
            [
                self.node_bin,
                helper_path,
                "--port",
                str(port),
                "--profile",
                self.profile_dir,
                "--chrome",
                self.chrome_path,
                "--url",
                LIVE_MAP_PAGE,
                "--key",
                RECAPTCHA_SITE_KEY,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        # wait for the ready line (browser launch + page load: ~5-12s)
        deadline = time.time() + 60
        while time.time() < deadline:
            if self._proc.poll() is not None:
                err = self._proc.stderr.read() or ""
                raise RuntimeError(f"token helper exited early:\n{err[:800]}")
            line = self._proc.stdout.readline()
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("ready"):
                self.chrome_version = str(msg.get("chromeVersion", ""))
                return
            raise RuntimeError(
                f"token helper reported error: {msg.get('error', 'unknown')}"
            )
        raise RuntimeError(
            "timed out waiting for the token helper (Chrome launch + page load)."
        )

    def _ensure(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            # Non-silent close: remove the dead session's temp profile dir so a
            # restart doesn't leak waze_recaptcha_* dirs in /tmp (the next
            # _spawn() overwrites self.profile_dir with a fresh mkdtemp).
            self.close()
            print(
                "[INFO] Starting Chrome session to mint reCAPTCHA tokens "
                "(small window, ~10s)..."
            )
            self._spawn()

    def get_token(self) -> str:
        """Mint one fresh single-use token (valid ~2 minutes)."""
        self._ensure()
        assert self._proc and self._proc.stdin
        for attempt in range(3):
            self._proc.stdin.write(json.dumps({"op": "token"}) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("ok"):
                return str(msg["token"])
            if attempt == 2:
                raise WazeApiError(f"reCAPTCHA token mint failed: {msg.get('error')}")
            time.sleep(0.5 * (attempt + 1))
        raise WazeApiError("reCAPTCHA token mint failed: no response from helper.")

    def close(self, silent: bool = False) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.stdin.write(json.dumps({"op": "shutdown"}) + "\n")
                self._proc.stdin.flush()
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None
        if not silent and self.profile_dir and os.path.isdir(self.profile_dir):
            shutil.rmtree(self.profile_dir, ignore_errors=True)
        self.profile_dir = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# Module-level lazy singleton so repeated query_waze()/scan_area() calls share
# one browser session. Set to False explicitly to disable automatic tokens.
_token_provider: RecaptchaTokenProvider | None = None
_provider_warned = False


def get_token_provider(force: bool = True) -> RecaptchaTokenProvider | None:
    """Return the shared token provider, lazily starting it when available."""
    global _token_provider, _provider_warned
    if not force:
        return _token_provider
    if _token_provider is None and _token_provider is not False:
        try:
            _token_provider = RecaptchaTokenProvider()
        except RuntimeError as e:
            if not _provider_warned:
                print(
                    f"[INFO] Automatic reCAPTCHA tokens unavailable ({e}). "
                    f"Requests will go out un-tokened (403 wall likely). "
                    f"You can supply your own via --token-file or --token-cmd."
                )
                _provider_warned = True
            _token_provider = False  # type: ignore[assignment]
    return (
        _token_provider if isinstance(_token_provider, RecaptchaTokenProvider) else None
    )


def _shutdown_provider():
    p = _token_provider
    if isinstance(p, RecaptchaTokenProvider):
        p.close()


atexit.register(_shutdown_provider)


def _external_token(token_file: str | None, token_cmd: str | None) -> str | None:
    """Fetch a fresh token from user-supplied file/command (re-read per call)."""
    try:
        if token_file:
            with open(token_file, "r", encoding="utf-8") as f:
                tok = f.read().strip()
            return tok or None
        if token_cmd:
            # shell=True is intentional: token_cmd is an operator-supplied
            # command from your own CLI (e.g. a pipe into a helper script),
            # not untrusted external input.
            out = subprocess.check_output(
                token_cmd, shell=True, text=True, timeout=30
            ).strip()
            return out or None
    except Exception as e:  # noqa: BLE001 - surface but don't crash the scan
        print(f"[WARNING] external token fetch failed: {e}")
    return None


# ==============================================================================
# DATA CLASSES
# ==============================================================================


@dataclass
class WazeAlert:
    """Represents a single Waze alert/report.

    Note on `uuid`: the current API returns a unique per-alert `id` (e.g.
    'alert-40014059/71b62f7f-...') rather than a `uuid`; we store whichever
    is present in this field so dedup/export keeps working across formats.
    """

    alert_type: str
    subtype: str | None
    latitude: float
    longitude: float
    timestamp: datetime
    city: str | None
    street: str | None
    country: str
    reliability: int
    confidence: int
    uuid: str
    thumbs_up: int = 0
    report_rating: int = 0
    report_description: str = ""
    provider: str = ""
    report_by: str = ""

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
            "report_description": self.report_description,
            "provider": self.provider,
            "report_by": self.report_by,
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
    west: float  # left longitude
    east: float  # right longitude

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


def _build_headers(provider: RecaptchaTokenProvider | None) -> dict[str, str]:
    """Browser-like headers with a User-Agent matching the local Chrome version."""
    major = "138"
    if provider and provider.chrome_version:
        m = "".join(ch for ch in provider.chrome_version.split(".")[0] if ch.isdigit())
        if m:
            major = m
    platform_token = (
        "Macintosh; Intel Mac OS X 10_15_7"
        if sys.platform == "darwin"
        else "Windows NT 10.0; Win64; x64"
        if sys.platform.startswith("win")
        else "X11; Linux x86_64"
    )
    return {
        k: v.format(ua_major=major, platform_token=platform_token)
        for k, v in BROWSER_HEADERS.items()
    }


def query_waze(
    bbox: BoundingBox,
    region: str = "na",
    types: str = "alerts,traffic",
    use_token: bool = True,
    token_file: str | None = None,
    token_cmd: str | None = None,
) -> dict:
    """
    Query the Waze live map API for alerts in a geographic area.

    The request is sent with browser headers plus a fresh single-use
    reCAPTCHA Enterprise token (X-Recaptcha-Token), which is what Google's
    edge requires. Tokens come from the local Chrome session when available,
    or from token_file/token_cmd when provided externally. Retries up to
    MAX_ATTEMPTS times with backoff on 403/5xx/network errors.

    Args:
        bbox: Geographic bounding box to search
        region: API region code ('na', 'row' or 'il')
        types: Comma list of data types (e.g. 'alerts,traffic')
        use_token: Mint automatic tokens via the embedded Chrome helper
        token_file / token_cmd: External fresh-token sources (see module doc)

    Returns:
        Raw JSON response from Waze API

    Raises:
        WazeApiError after MAX_ATTEMPTS failed attempts.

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
        "types": types,
    }

    provider = get_token_provider(force=True) if use_token else None
    headers = _build_headers(provider)
    last_error: str | None = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        h = dict(headers)
        token = _external_token(token_file, token_cmd) or (
            provider.get_token() if provider else None
        )
        if token:
            h["X-Recaptcha-Token"] = token

        try:
            response = requests.get(WAZE_API_URL, params=params, headers=h, timeout=30)
            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError:
                    # 200 with a non-JSON body (e.g. an HTML interstitial).
                    # On requests >= 2.27 this is already a RequestException,
                    # but catch it explicitly so an older requests can't turn
                    # it into an uncaught crash that kills the whole scan.
                    last_error = "HTTP 200 but body was not JSON"
                    retryable = True
            else:
                last_error = f"HTTP {response.status_code}"
                retryable = response.status_code in (403, 500, 502, 503, 504)
        except requests.RequestException as e:
            last_error = str(e)
            retryable = True

        if not retryable or attempt == MAX_ATTEMPTS:
            break
        time.sleep(RETRY_BACKOFF_S[min(attempt - 1, len(RETRY_BACKOFF_S) - 1)])

    hint = ""
    if "403" in (last_error or ""):
        src = (
            "local Chrome session"
            if provider
            else ("external source" if token_file or token_cmd else "no")
        )
        hint = (
            f"\n[INFO] Google's edge returned the 134-byte HTML 403 (via: 1.1 google) "
            f"with a token from {src}. This is their bot wall, not an auth error. "
            f"The automatic path needs Chrome + Node>=21; otherwise pass --token-file/--token-cmd."
        )
    raise WazeApiError(
        f"Waze API request failed after {MAX_ATTEMPTS} attempts: {last_error}{hint}"
    )


def parse_alerts(data: dict) -> list[WazeAlert]:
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
            # Extract location; skip alerts with no usable coordinates instead
            # of emitting a phantom (0, 0) point off the coast of Africa.
            location = alert.get("location") or {}
            latitude = location.get("y")
            longitude = location.get("x")
            if latitude is None or longitude is None:
                continue
            latitude = float(latitude)
            longitude = float(longitude)

            # Extract timestamp. pubMillis is epoch-UTC milliseconds; build an
            # aware UTC datetime so exports carry an offset and are comparable
            # regardless of the host/container timezone.
            pub_millis = alert.get("pubMillis", 0)
            timestamp = (
                datetime.fromtimestamp(pub_millis / 1000, tz=timezone.utc)
                if pub_millis
                else None
            )

            parsed = WazeAlert(
                alert_type=alert.get("type", "UNKNOWN"),
                subtype=alert.get("subtype") or None,
                latitude=latitude,
                longitude=longitude,
                timestamp=timestamp,
                city=alert.get("city"),
                street=alert.get("street"),
                country=alert.get("country", ""),
                reliability=alert.get("reliability", 0),
                confidence=alert.get("confidence", 0),
                # current API: 'id' ; older responses used 'uuid'
                uuid=alert.get("id") or alert.get("uuid", ""),
                thumbs_up=alert.get("nThumbsUp", 0),
                report_rating=alert.get("reportRating", 0),
                report_description=alert.get("reportDescription", ""),
                provider=alert.get("provider", ""),
                report_by=alert.get("reportBy", ""),
            )
            alerts.append(parsed)

        except Exception as e:
            print(f"[WARNING] Failed to parse alert: {e}")
            continue

    return alerts


def create_grid(bbox: BoundingBox, rows: int, cols: int) -> list[BoundingBox]:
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


def scan_area(
    bbox: BoundingBox,
    region: str = "na",
    types: str = "alerts,traffic",
    grid_size: int = 1,
    delay: float = 1.0,
) -> list[WazeAlert]:
    """
    Scan an area for Waze alerts, optionally using a grid for larger areas.

    Args:
        bbox: Area to scan
        region: API region code
        types: Comma list of data types (e.g. 'alerts,traffic')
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

        try:
            data = query_waze(cell, region=region, types=types)
        except WazeApiError as e:
            print(f"         [ERROR] {e}")
            if i < total and delay > 0:
                time.sleep(delay)
            continue
        alerts = parse_alerts(data)

        # Deduplicate (by API id; fall back to a composite key if absent so
        # that alerts without ids don't all collide on the empty string).
        new_count = 0
        for alert in alerts:
            key = alert.uuid or (
                f"{alert.alert_type}|{round(alert.latitude, 6)}|"
                f"{round(alert.longitude, 6)}|{alert.timestamp}"
            )
            if key not in seen_uuids:
                seen_uuids.add(key)
                all_alerts.append(alert)
                new_count += 1

        print(f"         Found {len(alerts)} alerts ({new_count} new)")

        if i < total and delay > 0:
            time.sleep(delay)

    return all_alerts


# ==============================================================================
# ANALYSIS FUNCTIONS
# ==============================================================================


def filter_by_type(alerts: list[WazeAlert], alert_type: str) -> list[WazeAlert]:
    """Filter alerts by type, matching a whole family by prefix.

    'POLICE' matches 'POLICE' and 'POLICE_VISIBLE', but a type that merely
    contains the word is not matched (e.g. 'ROAD' no longer matches
    'HAZARD_ON_ROAD', which the old substring test did by accident).
    """
    want = alert_type.upper()
    return [
        a
        for a in alerts
        if a.alert_type.upper() == want or a.alert_type.upper().startswith(want + "_")
    ]


def get_type_counts(alerts: list[WazeAlert]) -> dict[str, int]:
    """Get count of alerts by type."""
    counts = {}
    for alert in alerts:
        key = alert.alert_type
        if alert.subtype:
            key = f"{alert.alert_type}/{alert.subtype}"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: x[1], reverse=True))


def cluster_by_location(
    alerts: list[WazeAlert], precision: int = 3
) -> dict[str, list[WazeAlert]]:
    """
    Cluster alerts by approximate location.

    Args:
        alerts: List of alerts to cluster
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


def get_hotspots(alerts: list[WazeAlert], min_count: int = 3) -> list[tuple]:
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


def export_to_json(alerts: list[WazeAlert], filename: str) -> None:
    """Export alerts to JSON file."""
    data = [a.to_dict() for a in alerts]
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"[INFO] Exported {len(alerts)} alerts to {filename}")


def export_to_csv(alerts: list[WazeAlert], filename: str) -> None:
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


def export_to_kml(alerts: list[WazeAlert], filename: str) -> None:
    """Export alerts to KML for Google Earth."""
    from xml.sax.saxutils import escape

    kml_header = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
    <name>Waze Alerts</name>
"""
    kml_footer = """</Document>
</kml>"""

    placemarks = []
    for alert in alerts:
        # Every interpolated value is XML-escaped. An unescaped '&' or '<' in a
        # street/city name (common in real data) yields a file Google Earth
        # refuses to open. Real newlines join the description lines.
        desc_lines = [f"Type: {alert.type_description}"]
        if alert.street:
            desc_lines.append(f"Street: {alert.street}")
        if alert.timestamp:
            desc_lines.append(f"Time: {alert.timestamp.isoformat()}")
        desc = escape("\n".join(desc_lines))

        placemark = f"""    <Placemark>
        <name>{escape(alert.alert_type)}</name>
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
# DEMO / CLI
# ==============================================================================


def demo(out_dir: str = "."):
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
        print(f"\n{'=' * 50}")
        print(f"Querying: {city} (region: {region})")
        print("=" * 50)

        # Create bounding box around city center
        bbox = BoundingBox.from_center(lat, lon, delta=0.05)

        try:
            data = query_waze(bbox, region=region)
        except WazeApiError as e:
            print(f"\n[ERROR] {e}")
            continue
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
                street = (
                    (p.street or "Unknown street").encode("ascii", "replace").decode()
                )
                city_name = (p.city or "").encode("ascii", "replace").decode()
                print(f"  - {street}, {city_name}")
                print(f"    Type: {p.subtype or p.alert_type}")
                print(f"    Thumbs up: {p.thumbs_up}")

    # Export NYC data as example
    print("\n" + "=" * 50)
    print("Exporting NYC data...")
    print("=" * 50)

    bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)
    try:
        data = query_waze(bbox, region="na")
    except WazeApiError as e:
        print(f"\n[ERROR] {e}")
        return
    alerts = parse_alerts(data)

    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, "waze_alerts")
    export_to_json(alerts, base + ".json")
    export_to_csv(alerts, base + ".csv")
    export_to_kml(alerts, base + ".kml")

    print("\n" + "=" * 50)
    print("Demo complete!")
    print("\nUsage:")
    print("  from waze_osint import query_waze, parse_alerts, BoundingBox")
    print("  bbox = BoundingBox.from_center(40.7128, -74.006, delta=0.05)")
    print("  data = query_waze(bbox, region='na')")
    print("  alerts = parse_alerts(data)")
    print("=" * 50)


def _cli() -> None:
    """Small CLI wrapper: no args runs the demo; otherwise do a targeted scan."""
    parser = argparse.ArgumentParser(
        description="Waze live map OSINT scanner (auto reCAPTCHA-token aware). "
        "Run with no arguments for the original multi-city demo."
    )
    parser.add_argument("--lat", type=float, help="Center latitude")
    parser.add_argument("--lon", type=float, help="Center longitude")
    parser.add_argument(
        "--delta",
        type=float,
        default=0.05,
        help="Half-size of the square around --lat/--lon (default 0.05)",
    )
    parser.add_argument(
        "--region",
        choices=list(REGIONS),
        default="na",
        help="API region code (default na)",
    )
    parser.add_argument(
        "--types",
        default="alerts,traffic",
        help="Comma list of data types (default alerts,traffic)",
    )
    parser.add_argument(
        "--grid",
        type=int,
        default=1,
        help="Grid NxN subdivisions for large areas (default 1)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Seconds between API calls (default 1.0)",
    )
    parser.add_argument("--out-dir", default=".", help="Directory for exports")
    parser.add_argument(
        "--token-file",
        default=None,
        help="File with a fresh reCAPTCHA token (re-read per request)",
    )
    parser.add_argument(
        "--token-cmd",
        default=None,
        help="Shell command that prints a fresh token to stdout",
    )
    args = parser.parse_args()

    if args.lat is None or args.lon is None:
        demo(args.out_dir)
        return

    bbox = BoundingBox.from_center(args.lat, args.lon, delta=args.delta)
    alerts = scan_area(
        bbox,
        region=args.region,
        types=args.types,
        grid_size=args.grid,
        delay=args.delay,
    )

    print(f"\n[INFO] Total unique alerts: {len(alerts)}")
    counts = get_type_counts(alerts)
    for k, v in list(counts.items())[:10]:
        print(f"  {k}: {v}")

    os.makedirs(args.out_dir, exist_ok=True)
    base = os.path.join(args.out_dir, "waze_alerts")
    export_to_json(alerts, base + ".json")
    export_to_csv(alerts, base + ".csv")
    export_to_kml(alerts, base + ".kml")


if __name__ == "__main__":
    _cli()
