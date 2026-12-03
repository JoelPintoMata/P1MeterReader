#!/usr/bin/env python3
"""Poll a HomeWizard P1 meter, store readings in SQLite, serve a dashboard.

Standard library only. Start with: python3 app.py (Windows: py app.py)
(If another Python cannot look up the meter's .local name, pass the meter's
IP address: --meter 192.168.x.x)
"""
import argparse
import html
import json
import os
import re
import shutil
import socketserver
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import weather as weather_module

HERE = Path(__file__).resolve().parent
# Your settings and readings live in your home folder, apart from the code.
DATA = Path.home() / ".p1reader"

# Stored column -> field in the meter's /api/v1/data response.
FIELDS = {
    "power_w": "active_power_w",
    "l1_w": "active_power_l1_w",
    "l2_w": "active_power_l2_w",
    "l3_w": "active_power_l3_w",
    "import_kwh": "total_power_import_kwh",
    "export_kwh": "total_power_export_kwh",
    "gas_m3": "total_gas_m3",
    "tariff": "active_tariff",
    # Added in 1.9.0. Older databases get these columns on the next start.
    "import_t1_kwh": "total_power_import_t1_kwh",
    "import_t2_kwh": "total_power_import_t2_kwh",
    "export_t1_kwh": "total_power_export_t1_kwh",
    "export_t2_kwh": "total_power_export_t2_kwh",
    "v1": "active_voltage_l1_v",
    "v2": "active_voltage_l2_v",
    "v3": "active_voltage_l3_v",
    "a1": "active_current_l1_a",
    "a2": "active_current_l2_a",
    "a3": "active_current_l3_a",
    "sags1": "voltage_sag_l1_count",
    "sags2": "voltage_sag_l2_count",
    "sags3": "voltage_sag_l3_count",
    "swells1": "voltage_swell_l1_count",
    "swells2": "voltage_swell_l2_count",
    "swells3": "voltage_swell_l3_count",
    "failures": "any_power_fail_count",
    "long_failures": "long_power_fail_count",
}

# Averaged per point for the graphs per phase.
PHASES = ("l1_w", "l2_w", "l3_w", "v1", "v2", "v3", "a1", "a2", "a3")

# range -> width in seconds of one averaged point in the power graph
POWER_STEP = {"1h": 10, "24h": 300, "7d": 1800, "30d": 7200}


def read_changelog():
    return (HERE / "CHANGELOG.md").read_text(encoding="utf-8")


# The newest changelog entry is the version, so the two cannot disagree.
VERSION = re.search(r"^## (\S+)", read_changelog(), re.M).group(1)


def import_settings():
    """Create the data folder; bring over settings kept beside the code before 1.7.0."""
    DATA.mkdir(mode=0o700, exist_ok=True)
    for name in ("config.json", "prices.json"):
        if (HERE / name).exists() and not (DATA / name).exists():
            shutil.copy(HERE / name, DATA / name)
            print(f"Copied {name} to {DATA}", flush=True)


def import_readings():
    """Bring over readings kept beside the code before 1.7.0. The old file stays."""
    old, new = HERE / "readings.db", DATA / "readings.db"
    if not old.exists() or new.exists():
        return
    part = DATA / "readings.db.part"
    part.unlink(missing_ok=True)
    source, target = sqlite3.connect(str(old)), sqlite3.connect(str(part))
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    part.rename(new)
    print(f"Copied readings.db to {DATA}", flush=True)


def read_config():
    """Your own meter and location, kept in config.json and out of git."""
    path = DATA / "config.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def read_prices():
    """Prices in euros. Read on every request, so edits need no restart."""
    try:
        path = DATA / "prices.json"
        if not path.exists():
            path = HERE / "prices.example.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        prices = {key: float(data[key]) for key in ("import_per_kwh", "export_per_kwh", "gas_per_m3")}
        # Optional: separate rates for tariff 1 and 2. They only count in pairs.
        for kind in ("import", "export"):
            pair = [f"{kind}_t1_per_kwh", f"{kind}_t2_per_kwh"]
            if all(data.get(key) is not None for key in pair):
                prices.update({key: float(data[key]) for key in pair})
        return {**prices, "note": str(data.get("note", "")), "error": None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"error": f"prices.json could not be used: {exc!r}"}


def changelog_page():
    """The changelog as HTML. It only uses headings, lists and `code`."""
    body = []
    for line in read_changelog().splitlines():
        text = re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(line.lstrip("#- ")))
        if line.startswith("## "):
            body.append(f"<h2>{text}</h2>")
        elif line.startswith("# "):
            body.append(f"<h1>{text}</h1>")
        elif line.startswith("- "):
            body.append(f"<li>{text}</li>")
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>P1 meter changelog</title>'
        "<style>:root{color-scheme:light dark}body{font:15px/1.5 system-ui,sans-serif;max-width:680px;"
        "margin:28px auto;padding:0 20px}h1{font-size:20px}h2{font-size:15px;margin:24px 0 6px}"
        "li{margin-left:20px}</style>"
        f'<p><a href="/">Back to the dashboard</a></p>{"".join(body)}</html>'
    )


class Store:
    def __init__(self, path):
        self.path = str(path)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            columns = ", ".join(f"{c} REAL" for c in FIELDS)
            db.execute(f"CREATE TABLE IF NOT EXISTS readings (ts INTEGER PRIMARY KEY, {columns})")
            present = {row["name"] for row in db.execute("PRAGMA table_info(readings)")}
            for column in FIELDS:
                if column not in present:
                    db.execute(f"ALTER TABLE readings ADD COLUMN {column} REAL")
        db.close()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def add(self, ts, data):
        values = [data.get(field) for field in FIELDS.values()]
        marks = ",".join("?" * (len(values) + 1))
        db = self.connect()
        try:
            with db:
                db.execute(f"INSERT OR REPLACE INTO readings (ts, {', '.join(FIELDS)}) VALUES ({marks})",
                           [ts, *values])
        finally:
            db.close()

    def latest(self):
        db = self.connect()
        try:
            row = db.execute("SELECT * FROM readings ORDER BY ts DESC LIMIT 1").fetchone()
            return dict(row) if row else None
        finally:
            db.close()

    def history(self, range_name, now, max_gap):
        edges = bucket_edges(range_name, now)
        step = POWER_STEP[range_name]
        phases = ", ".join(f"AVG({c}) AS {c}" for c in PHASES)
        db = self.connect()
        try:
            power = [
                dict(r)
                for r in db.execute(
                    "SELECT (ts / ?) * ? AS t, AVG(power_w) AS avg, MIN(power_w) AS min, "
                    "MAX(power_w) AS max, MIN(tariff) AS t_min, MAX(tariff) AS t_max, "
                    f"{phases} FROM readings WHERE ts >= ? AND ts <= ? AND power_w IS NOT NULL "
                    "GROUP BY ts / ? ORDER BY t",
                    (step, step, edges[0], now, step),
                )
            ]
            peak = db.execute(
                # Highest average import over a clock quarter, from the counter.
                # Quarters with less than 13 minutes of readings do not count.
                "SELECT ts / 900 * 900 AS t, (MAX(import_kwh) - MIN(import_kwh)) * 3600000.0 "
                "/ (MAX(ts) - MIN(ts)) AS w FROM readings WHERE ts >= ? AND ts <= ? "
                "GROUP BY ts / 900 HAVING MAX(ts) - MIN(ts) >= 780 AND w IS NOT NULL "
                "ORDER BY w DESC LIMIT 1", (edges[0], now),
            ).fetchone()
            first = db.execute("SELECT * FROM readings ORDER BY ts LIMIT 1").fetchone()
            at_edge = [
                db.execute(
                    "SELECT * FROM readings WHERE ts <= ? ORDER BY ts DESC LIMIT 1", (min(e, now),)
                ).fetchone()
                for e in edges
            ]
        finally:
            db.close()

        usage = []
        for i, (start, end) in enumerate(zip(edges, edges[1:])):
            before, after = at_edge[i] or first, at_edge[i + 1]
            item = {"t": start, "end": end, "gap": False, **dict.fromkeys(COUNTERS)}
            # Only fill a bucket that has readings of its own.
            if after and after["ts"] > start and after["ts"] > before["ts"]:
                item.update(used(before, after))
                # The counters kept running while the app was off, so this
                # bucket also holds usage from before it started.
                item["gap"] = start - before["ts"] > max_gap
            usage.append(item)

        before, after = at_edge[0] or first, at_edge[-1]
        totals = dict.fromkeys(COUNTERS)
        if after and after["ts"] > edges[0] and after["ts"] > before["ts"]:
            totals = used(before, after)
        # The counters catch up after a break, so a total is exact as long as
        # there is a reading close to both ends of the period.
        complete = bool(
            at_edge[0] and after
            and edges[0] - at_edge[0]["ts"] <= max_gap
            and now - after["ts"] <= max_gap
        )
        return {"start": edges[0], "end": now, "step": step, "power": power,
                "usage": usage, "totals": totals, "complete": complete,
                "peak": dict(peak) if peak else None}

    def today(self, now, max_gap):
        """Usage since midnight, or since the first reading after it."""
        midnight = int(datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        db = self.connect()
        try:
            start = db.execute("SELECT * FROM readings WHERE ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 1",
                               (midnight - max_gap, midnight)).fetchone()
            whole = start is not None
            if not whole:
                start = db.execute("SELECT * FROM readings WHERE ts > ? ORDER BY ts LIMIT 1", (midnight,)).fetchone()
            last = db.execute("SELECT * FROM readings ORDER BY ts DESC LIMIT 1").fetchone()
        finally:
            db.close()
        if not start or last["ts"] < midnight:
            return None
        return {
            **used(start, last),
            "since": midnight if whole else start["ts"],
            "whole": whole,
        }

    def full_days(self, now, max_gap):
        """Usage of each finished day with readings close to both midnights."""
        edges, days = bucket_edges("30d", now)[:-1], {}
        db = self.connect()
        try:
            at = [db.execute("SELECT * FROM readings WHERE ts <= ? ORDER BY ts DESC LIMIT 1", (e,)).fetchone()
                  for e in edges]
        finally:
            db.close()
        for start, end, before, after in zip(edges, edges[1:], at, at[1:]):
            if before and start - before["ts"] <= max_gap and end - after["ts"] <= max_gap:
                days[datetime.fromtimestamp(start).date()] = {
                    "gas": difference(before, after, "gas_m3"),
                    "export": difference(before, after, "export_kwh"),
                }
        return days


# name in the API -> stored counter
COUNTERS = {
    "import": "import_kwh", "import_t1": "import_t1_kwh", "import_t2": "import_t2_kwh",
    "export": "export_kwh", "export_t1": "export_t1_kwh", "export_t2": "export_t2_kwh",
    "gas": "gas_m3",
}


def used(before, after):
    return {name: difference(before, after, column) for name, column in COUNTERS.items()}


def failure_log(telegram):
    """Long power failures from the raw telegram: when the power came back, and for how long it was off."""
    line = re.search(r"^1-0:99\.97\.0(.*)$", telegram, re.M)
    log = []
    for stamp, season, seconds in re.findall(r"\((\d{12})([SW])\)\((\d+)\*s\)", line.group(1) if line else ""):
        zone = timezone(timedelta(hours=2 if season == "S" else 1))
        end = datetime.strptime(stamp, "%y%m%d%H%M%S").replace(tzinfo=zone)
        log.append({"end": int(end.timestamp()), "seconds": int(seconds)})
    return sorted(log, key=lambda item: -item["end"])


def difference(before, after, column):
    if before[column] is None or after[column] is None:
        return None
    return round(after[column] - before[column], 3)


def earlier(range_name, now, periods):
    """The same moment a number of periods ago, in local time."""
    if range_name == "1h":
        return now - 3600 * periods
    days = {"24h": 1, "7d": 7, "30d": 30}[range_name] * periods
    # Calendar days keep the same clock time across daylight saving changes.
    return int((datetime.fromtimestamp(now) - timedelta(days=days)).timestamp())


def bucket_edges(range_name, now):
    """Bucket boundaries in local time; the last bucket is the current one."""
    current = datetime.fromtimestamp(now)
    if range_name in ("1h", "24h"):
        width, count = (300, 12) if range_name == "1h" else (3600, 24)
        last = now - now % width
        return [last - width * i for i in range(count - 1, -1, -1)] + [last + width]
    count = 7 if range_name == "7d" else 30
    midnight = current.replace(hour=0, minute=0, second=0, microsecond=0)
    # Step by calendar day so daylight saving changes stay aligned.
    return [int((midnight - timedelta(days=d)).timestamp()) for d in range(count - 1, -2, -1)]


class Poller(threading.Thread):
    def __init__(self, url, interval, store):
        super().__init__(daemon=True)
        self.url, self.interval, self.store = url, interval, store
        self.error = None
        self.failures = []
        self.next_telegram = 0

    def read_telegram(self):
        """The failure log is only in the raw telegram. It rarely changes, so read it hourly."""
        if time.monotonic() < self.next_telegram:
            return
        try:
            with urllib.request.urlopen(self.url.replace("/data", "/telegram"), timeout=10) as response:
                self.failures = failure_log(response.read().decode("ascii", "replace"))
            self.next_telegram = time.monotonic() + 3600
        except Exception:  # never let this stop the readings
            self.next_telegram = time.monotonic() + 300

    def run(self):
        while True:
            started = time.monotonic()
            try:
                with urllib.request.urlopen(self.url, timeout=10) as response:
                    data = json.load(response)
                self.store.add(int(time.time()), data)
                if self.error:
                    print("Meter is reachable again", flush=True)
                self.error = None
                self.read_telegram()
            except Exception as exc:  # keep polling whatever goes wrong
                if not self.error:
                    print(f"Could not read the meter: {exc}", flush=True)
                self.error = str(exc) or type(exc).__name__
            time.sleep(max(0.5, self.interval - (time.monotonic() - started)))


class Server(ThreadingHTTPServer):
    # On Windows this option would let two copies share the port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        # HTTPServer also looks up its own hostname here, which can hang for
        # 35 seconds. The name is never used, so skip the lookup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_handler(store, poller, weather):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                page = (HERE / "index.html").read_bytes()
                self.reply(200, page, "text/html; charset=utf-8")
            elif url.path == "/changelog":
                self.reply(200, changelog_page().encode(), "text/html; charset=utf-8")
            elif url.path == "/api/latest":
                self.reply_json({
                    "reading": store.latest(),
                    "today": store.today(int(time.time()), max(120, poller.interval * 4)),
                    "failure_log": poller.failures,
                    "error": poller.error,
                    "interval": poller.interval,
                    "version": VERSION,
                    "prices": read_prices(),
                    "now": int(time.time()),
                })
            elif url.path == "/api/weather":
                if not weather or not weather.data:
                    self.reply_json({"enabled": bool(weather), "error": weather and weather.error})
                else:
                    now = int(time.time())
                    days = store.full_days(now, max(120, poller.interval * 4))
                    self.reply_json({
                        "enabled": True,
                        "error": weather.error,
                        "place": weather.place,
                        "current": weather.data["current"],
                        "insights": weather_module.insights(weather, store.latest(), days, now),
                    })
            elif url.path == "/api/history":
                query = parse_qs(url.query)
                name = query.get("range", ["24h"])[0]
                previous = query.get("previous", ["0"])[0]
                if name not in POWER_STEP or previous not in ("0", "1", "2", "3"):
                    self.reply_json({"error": "unknown range or number of periods"}, 400)
                else:
                    gap = max(120, poller.interval * 4)
                    now = int(time.time())
                    result = store.history(name, now, gap)
                    # Earlier periods stop at the same point as the current one.
                    result["previous"] = [
                        store.history(name, earlier(name, now, n), gap)
                        for n in range(1, int(previous) + 1)
                    ]
                    self.reply_json(result)
            else:
                self.reply_json({"error": "not found"}, 404)

        def reply_json(self, value, status=200):
            self.reply(status, json.dumps(value).encode(), "application/json")

        def reply(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


def main():
    import_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    try:
        config = read_config()
    except ValueError as exc:
        parser.error(f"config.json is not valid JSON: {exc}")
    parser.add_argument("--meter", default=os.environ.get("P1_METER") or config.get("meter"), help="meter hostname or IP address")
    parser.add_argument("--interval", type=int, default=10, help="seconds between readings")
    parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to open it to your network")
    parser.add_argument("--port", type=int, default=8321)
    parser.add_argument("--db", default=str(DATA / "readings.db"))
    parser.add_argument("--location", default=config.get("location", "off"),
                        help="latitude,longitude for the weather, or 'off'")
    args = parser.parse_args()
    if not args.meter:
        parser.error(f"set the meter's hostname in {DATA / 'config.json'}, P1_METER or --meter")
    if args.interval < 1:
        parser.error("--interval must be at least 1")

    weather = None
    if args.location != "off":
        try:
            latitude, longitude = map(float, args.location.split(","))
        except ValueError:
            parser.error("--location must look like 52.10,5.18")
        weather = weather_module.Weather(latitude, longitude)

    # Take the port first: it fails if an older copy is still running and
    # adding readings, so nothing is copied too early.
    server = Server((args.host, args.port), None)
    if args.db == str(DATA / "readings.db"):
        import_readings()
    store = Store(args.db)
    poller = Poller(f"http://{args.meter}/api/v1/data", args.interval, store)
    server.RequestHandlerClass = make_handler(store, poller, weather)
    poller.start()
    if weather:
        weather.start()
    print(f"Reading {args.meter} every {args.interval} s. Dashboard: http://localhost:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")


if __name__ == "__main__":
    main()
