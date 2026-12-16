#!/usr/bin/env python3
"""
stat1090 Web Server & Dynamic Graph Renderer
Serves web interface and dynamically generates graphs for 'range', 'signal', and 'aircraft'
with custom 'from' and 'till' time ranges.
"""

import os
import sys
import re
import time
import json
import configparser
import tempfile
import subprocess
import threading
import urllib.parse
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from datetime import datetime

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """Multithreaded HTTP server handling concurrent graph requests cleanly."""
    daemon_threads = True
    allow_reuse_address = True

PORT = int(os.environ.get("PORT", "8080"))
HOST = os.environ.get("HOST", "0.0.0.0")
BASE_DIR = os.path.dirname(os.path.realpath(__file__))
HTML_DIR = os.path.join(BASE_DIR, "html")
GRAPH_CACHE_TTL = int(os.environ.get("GRAPH_CACHE_TTL", "20"))
GRAPH_CACHE_MAX = 64
MAX_CONCURRENT_RENDERS = int(os.environ.get("MAX_CONCURRENT_RENDERS", "4"))

RENDER_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_RENDERS)
_CACHE_LOCK = threading.Lock()
_GRAPH_CACHE = {}
_UI_CONF_LOCK = threading.Lock()
_UI_CONF_CACHE = {"path": None, "mtime": None, "value": {"limit_history": True, "max_history_days": 30}}


def _resolve_config_path():
    env_path = os.environ.get("STAT1090_CONF")
    candidates = [
        env_path,
        "/etc/default/stat1090.conf",
        os.path.join(BASE_DIR, "stat1090.conf"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def get_ui_config():
    """Read [ui] settings from stat1090.conf with mtime caching."""
    defaults = {"limit_history": True, "max_history_days": 30}
    conf_path = _resolve_config_path()
    if not conf_path:
        return dict(defaults)

    try:
        mtime = os.path.getmtime(conf_path)
    except OSError:
        return dict(defaults)

    with _UI_CONF_LOCK:
        if _UI_CONF_CACHE["path"] == conf_path and _UI_CONF_CACHE["mtime"] == mtime:
            return dict(_UI_CONF_CACHE["value"])

        limit_history = defaults["limit_history"]
        max_history_days = defaults["max_history_days"]
        try:
            parser = configparser.ConfigParser()
            parser.read(conf_path)
            if parser.has_section("ui"):
                limit_history = parser.getboolean("ui", "limit_history", fallback=True)
                max_history_days = parser.getint("ui", "max_history_days", fallback=30)
        except Exception as exc:
            print(f"[WARN] Failed to read [ui] from {conf_path}: {exc}", file=sys.stderr)

        if max_history_days <= 0:
            limit_history = False
            max_history_days = 0

        value = {
            "limit_history": bool(limit_history),
            "max_history_days": int(max_history_days),
        }
        _UI_CONF_CACHE["path"] = conf_path
        _UI_CONF_CACHE["mtime"] = mtime
        _UI_CONF_CACHE["value"] = value
        return dict(value)

def find_stat_sh():
    candidates = [
        os.path.join(BASE_DIR, "stat1090.sh"),
        "/usr/share/stat1090/stat1090.sh",
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]

STAT_SH = find_stat_sh()
STATUS_GRAPHS = [
    "aircraft", "range", "signal", "messages", "tracks",
    "traffic", "cpu", "temperature", "memory", "sensor", "humidity"
]
ALLOWED_GRAPHS = {
    'messages', 'messages_received', 'message_rate',
    'aircraft', 'aircraft_seen',
    'tracks', 'tracks_seen', 'adsb_tracks_seen',
    'range', 'adsb_range',
    'signal', 'signal_level',
    'traffic', 'landings', 'departures', 'arrivals',
    'cpu', 'cpu_usage', 'cpu_utilization',
    'temperature', 'temp',
    'memory', 'mem',
    'sensor', 'ambient', 'sht30', 'environment', 'ambient_temp', 'sensor_temp',
    'humidity', 'ambient_humidity', 'sensor_humidity', 'hum',
}

def sanitize_time_param(val):
    """Sanitize time inputs to prevent option/shell injection while allowing timestamps, dates, and relative formats."""
    if not val:
        return ""
    val = val.strip()
    if val.startswith("--"):
        return ""
    # Allow epoch numbers, relative times like 24h, 7d, ISO strings like 2026-07-22T10:00:00Z
    if re.match(r'^[a-zA-Z0-9\:\-\+\._]{1,64}$', val):
        return val
    return ""

def sanitize_host_param(val):
    """Sanitize host parameter to prevent path traversal."""
    if not val:
        return "localhost"
    val = val.strip()
    if ".." in val or val.startswith("-") or val.startswith("."):
        return "localhost"
    if re.match(r'^[a-zA-Z0-9._-]{1,64}$', val):
        return val
    return "localhost"

class Stat1090RequestHandler(SimpleHTTPRequestHandler):
    timeout = 10

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=HTML_DIR, **kwargs)

    def do_HEAD(self):
        return self._dispatch_request(send_body=False)

    def do_GET(self):
        return self._dispatch_request(send_body=True)

    def _dispatch_request(self, send_body=True):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # Dynamic graph generation endpoint
        if path in ("/api/graph", "/stat1090/api/graph", "/graph", "/graphs"):
            return self.handle_graph_request(query, send_body=send_body)

        # API status endpoint
        if path in ("/api/status", "/stat1090/api/status", "/status"):
            return self.handle_status_request(send_body=send_body)

        # Fallback to serving static HTML assets
        if send_body:
            return super().do_GET()
        return super().do_HEAD()

    def handle_graph_request(self, query, send_body=True):
        graph_type = query.get("type", query.get("graph", ["aircraft"]))[0]
        from_val = query.get("from", ["24h"])[0]
        till_val = query.get("till", ["now"])[0]
        host_val = query.get("host", ["localhost"])[0]

        # Standardize graph type
        if graph_type == "adsb_range":
            graph_type = "range"
        elif graph_type in ("signal_level", "dbfs"):
            graph_type = "signal"
        elif graph_type in ("aircraft_seen", "aircrafts"):
            graph_type = "aircraft"
        elif graph_type in ("message_rate", "messages_received", "msgs"):
            graph_type = "messages"
        elif graph_type in ("tracks_seen", "adsb_tracks_seen"):
            graph_type = "tracks"
        elif graph_type in ("landings", "arrivals", "departures"):
            graph_type = "traffic"
        elif graph_type in ("cpu_usage", "cpu_utilization"):
            graph_type = "cpu"
        elif graph_type == "temp":
            graph_type = "temperature"
        elif graph_type == "mem":
            graph_type = "memory"
        elif graph_type in ("ambient", "sht30", "environment", "ambient_temp", "sensor_temp"):
            graph_type = "sensor"
        elif graph_type in ("ambient_humidity", "sensor_humidity", "hum"):
            graph_type = "humidity"

        if graph_type not in ALLOWED_GRAPHS:
            self.send_error(400, f"Invalid graph type. Allowed: {', '.join(sorted(ALLOWED_GRAPHS))}")
            return

        clean_from = sanitize_time_param(from_val) or "24h"
        clean_till = sanitize_time_param(till_val) or "now"
        clean_host = sanitize_host_param(host_val)

        # Convert ISO datetime (e.g. 2026-07-22T14:30) to epoch timestamp if passed from datetime-local input
        clean_from = self.convert_iso_to_epoch(clean_from)
        clean_till = self.convert_iso_to_epoch(clean_till)
        theme_val = query.get("theme", query.get("colorscheme", ["dark"]))[0].lower()
        if theme_val in ("light", "bright"):
            theme_val = "light"
        else:
            theme_val = "dark"

        cache_key = (graph_type, clean_from, clean_till, clean_host, theme_val)
        now_ts = time.time()
        if GRAPH_CACHE_TTL > 0:
            with _CACHE_LOCK:
                cached = _GRAPH_CACHE.get(cache_key)
                if cached and (now_ts - cached[0]) < GRAPH_CACHE_TTL:
                    return self._send_png(cached[1], send_body=send_body)

        acquired = RENDER_SEMAPHORE.acquire(timeout=10)
        if not acquired:
            self.send_error(503, "Server busy rendering graphs")
            return

        # Generate PNG in temporary file
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_file:
            tmp_path = tmp_file.name

        try:
            cmd = ["bash", STAT_SH, graph_type, tmp_path, clean_from, clean_till, clean_host, "", theme_val]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)

            if result.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                with open(tmp_path, "rb") as f:
                    png_data = f.read()

                if GRAPH_CACHE_TTL > 0:
                    with _CACHE_LOCK:
                        if len(_GRAPH_CACHE) >= GRAPH_CACHE_MAX:
                            oldest_key = min(_GRAPH_CACHE, key=lambda k: _GRAPH_CACHE[k][0])
                            del _GRAPH_CACHE[oldest_key]
                        _GRAPH_CACHE[cache_key] = (time.time(), png_data)

                self._send_png(png_data, send_body=send_body)
            else:
                err_msg = result.stderr.strip() or f"Graph script exited with code {result.returncode}."
                print(f"[ERROR] Graph generation failed for {graph_type}: {err_msg}", file=sys.stderr)
                self.send_error(500, "Graph generation failed")
        except Exception as e:
            print(f"[ERROR] Exception generating graph {graph_type}: {str(e)}", file=sys.stderr)
            self.send_error(500, "Internal server error")
        finally:
            RENDER_SEMAPHORE.release()
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _send_png(self, png_data, send_body=True):
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png_data)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.end_headers()
        if send_body:
            self.wfile.write(png_data)

    def convert_iso_to_epoch(self, val):
        if not val or val == "now":
            return val
        if "T" in val or "-" in val:
            val_clean = val.replace("T", " ")
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(val_clean, fmt)
                    return str(int(dt.timestamp()))
                except ValueError:
                    pass
        return val

    def handle_status_request(self, send_body=True):
        db_dir = "/var/lib/collectd/rrd"
        if os.path.exists("/run/collectd/localhost"):
            db_dir = "/run/collectd"
            
        status = {
            "name": "stat1090",
            "status": "online",
            "time": datetime.now().isoformat(),
            "epoch": int(time.time()),
            "graphs": STATUS_GRAPHS,
            "db_path": db_dir,
            "rrdtool_installed": os.path.exists("/usr/bin/rrdtool") or os.path.exists("/usr/local/bin/rrdtool"),
            "ui": get_ui_config()
        }
        body = json.dumps(status, indent=2).encode('utf-8')
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

def main():
    print(f"Starting stat1090 server on {HOST}:{PORT}")
    print(f"Serving web interface from: {HTML_DIR}")
    print(f"Graph renderer script: {STAT_SH}")
    
    server = ThreadingHTTPServer((HOST, PORT), Stat1090RequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down stat1090 server.")
        server.server_close()

if __name__ == "__main__":
    main()
