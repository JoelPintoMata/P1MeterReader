#!/usr/bin/env python3
"""Poll a HomeWizard P1 meter, store readings in SQLite, serve a dashboard.

Standard library only. Start with: python3 app.py (Windows: py app.py)
(If another Python cannot look up the meter's .local name, pass the meter's
IP address: --meter 192.168.x.x)
"""
import argparse
import csv
import html
import io
import json
import os
import re
import shutil
import socketserver
import sqlite3
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import weather as weather_module
from alerts import Alerts
import thermostat as thermostat_module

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
            db.execute("CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY, ts INTEGER, kind TEXT, text TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS thermostat (ts INTEGER PRIMARY KEY, temp REAL, target REAL, "
                       "heating REAL, mode REAL, humidity REAL)")
            db.execute("CREATE TABLE IF NOT EXISTS temperatures (place TEXT, day TEXT, temp REAL, PRIMARY KEY (place, day))")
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

    def save_temperatures(self, place, days):
        """Keep daily averages, because the weather service only looks back three months here."""
        db = self.connect()
        try:
            with db:
                db.executemany("INSERT OR REPLACE INTO temperatures VALUES (?, ?, ?)",
                               [(place, day.isoformat(), temp) for day, temp in days.items()])
        finally:
            db.close()

    def temperatures(self, place):
        db = self.connect()
        try:
            return {date.fromisoformat(r["day"]): r["temp"]
                    for r in db.execute("SELECT day, temp FROM temperatures WHERE place = ?", (place,))}
        finally:
            db.close()

    def add_thermostat(self, ts, reading):
        db = self.connect()
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO thermostat VALUES (?, ?, ?, ?, ?, ?)",
                           (ts, *(reading.get(k) for k in ("temp", "target", "heating", "mode", "humidity"))))
        finally:
            db.close()

    def thermostat_points(self, start, end, step):
        db = self.connect()
        try:
            return [dict(r) for r in db.execute(
                "SELECT ts / ? * ? AS t, AVG(temp) AS temp, AVG(target) AS target, AVG(heating) AS heating "
                "FROM thermostat WHERE ts >= ? AND ts <= ? GROUP BY ts / ? ORDER BY t", (step, step, start, end, step))]
        finally:
            db.close()

    def indoor_days(self, now, count=731):
        """Per full day: average indoor temperature and hours of heating."""
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        days, db = {}, self.connect()
        try:
            for n in range(count, 0, -1):
                start = int((midnight - timedelta(days=n)).timestamp())
                end = int((midnight - timedelta(days=n - 1)).timestamp())
                row = db.execute("SELECT COUNT(*) AS c, AVG(temp) AS temp, AVG(heating) AS heating, "
                                 "MIN(ts) AS first, MAX(ts) AS last FROM thermostat WHERE ts >= ? AND ts < ?",
                                 (start, end)).fetchone()
                # Only days that were followed nearly all day, so the hours are right.
                if row["c"] and row["last"] - row["first"] >= (end - start) * 0.9 and row["temp"] is not None:
                    days[datetime.fromtimestamp(start).date()] = {
                        "temp": row["temp"], "hours": None if row["heating"] is None else row["heating"] * (end - start) / 3600}
        finally:
            db.close()
        return days

    def add_alert(self, ts, kind, text):
        db = self.connect()
        try:
            with db:
                db.execute("INSERT INTO alerts (ts, kind, text) VALUES (?, ?, ?)", (ts, kind, text))
        finally:
            db.close()

    def alerts(self, limit=20):
        db = self.connect()
        try:
            return [dict(r) for r in db.execute("SELECT ts, kind, text FROM alerts ORDER BY id DESC LIMIT ?", (limit,))]
        finally:
            db.close()

    def rows(self, start, end):
        """Every stored reading in a period, one at a time, for the CSV export."""
        db = self.connect()
        try:
            yield from db.execute("SELECT * FROM readings WHERE ts >= ? AND ts <= ? ORDER BY ts", (start, end))
        finally:
            db.close()

    def period(self, start, end, max_gap):
        """Totals between two moments, and whether readings reach both ends."""
        db = self.connect()
        try:
            before, after = reading_at(db, start), reading_at(db, end)
            whole = bool(before and after)
            if not before:
                before = db.execute("SELECT * FROM readings WHERE ts > ? ORDER BY ts LIMIT 1", (start,)).fetchone()
            if not after:
                after = db.execute("SELECT * FROM readings WHERE ts <= ? ORDER BY ts DESC LIMIT 1", (end,)).fetchone()
            peak = find_peak(db, start, end)
        finally:
            db.close()
        known = before and after and after["ts"] > start and after["ts"] > before["ts"]
        return {"start": start, "end": end, "complete": whole, "peak": dict(peak) if peak else None,
                "totals": used(before, after) if known else dict.fromkeys(COUNTERS)}

    def summary(self, now, max_gap):
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        def day(n):
            return int((midnight - timedelta(days=n)).timestamp())
        return [{"name": name, **self.period(day(a), day(b), max_gap)} for name, a, b in (
            ("Yesterday", 1, 0), ("The day before", 2, 1), ("Last 7 full days", 7, 0), ("The 7 days before", 14, 7))]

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
            peak = find_peak(db, edges[0], now)
            first = db.execute("SELECT * FROM readings ORDER BY ts LIMIT 1").fetchone()
            # Counters at each boundary: estimated when it falls in a short gap,
            # otherwise the last reading before it.
            at_edge = [
                (reading_at(db, e) if e < now else None) or db.execute(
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
            start = reading_at(db, midnight)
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

    def full_days(self, now, max_gap, count=30):
        """Usage of each finished day whose midnights are known or can be estimated."""
        midnight, days = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0), {}
        edges = [int((midnight - timedelta(days=n)).timestamp()) for n in range(count - 1, -1, -1)]
        db = self.connect()
        try:
            oldest = db.execute("SELECT MIN(ts) FROM readings").fetchone()[0]
            edges = [e for e in edges if oldest is not None and e >= oldest - 86400]
            at = [reading_at(db, e) for e in edges]
        finally:
            db.close()
        for start, end, before, after in zip(edges, edges[1:], at, at[1:]):
            if before and after:
                days[datetime.fromtimestamp(start).date()] = {
                    "gas": difference(before, after, "gas_m3"),
                    "export": difference(before, after, "export_kwh"),
                }
        return days


# Longest stretch without readings that a day boundary may fall in. The
# counters only go up, so the reading at the boundary can be estimated from
# the readings either side; the gas meter itself only updates every 5 minutes.
BRIDGE = 3600


def reading_at(db, ts, bridge=BRIDGE):
    """The counters at a moment: exact, or estimated between the readings either side."""
    before = db.execute("SELECT * FROM readings WHERE ts <= ? ORDER BY ts DESC LIMIT 1", (ts,)).fetchone()
    if before and before["ts"] == ts:
        return dict(before)
    after = db.execute("SELECT * FROM readings WHERE ts > ? ORDER BY ts LIMIT 1", (ts,)).fetchone()
    if not before or not after or after["ts"] - before["ts"] > bridge:
        return None
    share = (ts - before["ts"]) / (after["ts"] - before["ts"])
    estimate = {"ts": ts}
    for column in COUNTERS.values():
        a, b = before[column], after[column]
        estimate[column] = None if a is None or b is None else a + (b - a) * share
    return estimate


# name in the API -> stored counter
COUNTERS = {
    "import": "import_kwh", "import_t1": "import_t1_kwh", "import_t2": "import_t2_kwh",
    "export": "export_kwh", "export_t1": "export_t1_kwh", "export_t2": "export_t2_kwh",
    "gas": "gas_m3",
}


def find_peak(db, start, end):
    """Highest average import over a clock quarter, from the counter.

    Quarters with less than 13 minutes of readings do not count."""
    return db.execute(
        "SELECT ts / 900 * 900 AS t, (MAX(import_kwh) - MIN(import_kwh)) * 3600000.0 "
        "/ (MAX(ts) - MIN(ts)) AS w FROM readings WHERE ts >= ? AND ts <= ? "
        "GROUP BY ts / 900 HAVING MAX(ts) - MIN(ts) >= 780 AND w IS NOT NULL "
        "ORDER BY w DESC LIMIT 1", (start, end),
    ).fetchone()


def cost(usage, key, prices):
    """Euros for usage, the same way as cost() in index.html."""
    if prices["error"] or not usage or usage.get(key) is None:
        return None
    if key == "gas":
        return usage["gas"] * prices["gas_per_m3"]
    parts = [(usage.get(f"{key}_{t}"), prices.get(f"{key}_{t}_per_kwh")) for t in ("t1", "t2")]
    if all(amount is not None and rate is not None for amount, rate in parts):
        return sum(amount * rate for amount, rate in parts)
    return usage[key] * prices[f"{key}_per_kwh"]


def home_assistant(store, poller, now, max_gap):
    """One flat object, easy to read with Home Assistant's REST integration."""
    reading, today, prices = store.latest() or {}, store.today(now, max_gap) or {}, read_prices()
    costs = {key: cost(today, key, prices) for key in ("import", "export", "gas")}
    known = [value for value in costs.values() if value is not None]
    net = sum(-v if k == "export" else v for k, v in costs.items() if v is not None) if known else None
    return {
        "online": poller.error is None and bool(reading),
        "alert": "; ".join(poller.alerts.active.values()) or "none",
        "power_w": reading.get("power_w"),
        "import_kwh": reading.get("import_kwh"),
        "export_kwh": reading.get("export_kwh"),
        "gas_m3": reading.get("gas_m3"),
        "today_import_kwh": today.get("import"),
        "today_export_kwh": today.get("export"),
        "today_gas_m3": today.get("gas"),
        "today_net_cost_eur": None if net is None else round(net, 2),
        "today_is_whole_day": today.get("whole"),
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
    def __init__(self, url, interval, store, alerts):
        super().__init__(daemon=True)
        self.url, self.interval, self.store, self.alerts = url, interval, store, alerts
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
            started, power = time.monotonic(), None
            try:
                with urllib.request.urlopen(self.url, timeout=10) as response:
                    data = json.load(response)
                self.store.add(int(time.time()), data)
                power = data.get("active_power_w", 0)
                if self.error:
                    print("Meter is reachable again", flush=True)
                self.error = None
                self.read_telegram()
            except Exception as exc:  # keep polling whatever goes wrong
                if not self.error:
                    print(f"Could not read the meter: {exc}", flush=True)
                self.error = str(exc) or type(exc).__name__
            try:
                self.alerts.check(time.time(), power)
            except Exception as exc:
                print(f"Could not check the alerts: {exc}", flush=True)
            time.sleep(max(0.5, self.interval - (time.monotonic() - started)))


class Server(ThreadingHTTPServer):
    # On Windows this option would let two copies share the port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        # HTTPServer also looks up its own hostname here, which can hang for
        # 35 seconds. The name is never used, so skip the lookup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_handler(store, poller, weather, thermostat):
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
                    "thermostat": {"enabled": thermostat.enabled, "latest": thermostat.latest, "error": thermostat.error}
                    if thermostat.enabled else None,
                    "alerts": {"active": list(poller.alerts.active.values()), "log": store.alerts(),
                               "high_w": poller.alerts.high_w, "offline_s": poller.alerts.offline_s,
                               "sends": bool(poller.alerts.url)},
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
            elif url.path == "/api/heating":
                if not weather:
                    self.reply_json({"enabled": False})
                else:
                    now = int(time.time())
                    days = store.full_days(now, max(120, poller.interval * 4), 731)
                    indoor = store.indoor_days(now) if thermostat.enabled else {}
                    self.reply_json({"enabled": True, **weather_module.heating(
                        days, store.temperatures(weather.place), datetime.fromtimestamp(now).date(), indoor)})
            elif url.path == "/api/summary":
                self.reply_json(store.summary(int(time.time()), max(120, poller.interval * 4)))
            elif url.path == "/api/home-assistant":
                self.reply_json(home_assistant(store, poller, int(time.time()), max(120, poller.interval * 4)))
            elif url.path in ("/readings.csv", "/usage.csv"):
                name = parse_qs(url.query).get("range", ["24h"])[0]
                if name not in POWER_STEP:
                    self.reply_json({"error": "unknown range"}, 400)
                else:
                    self.reply_csv(url.path[1:], name)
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
                    if thermostat.enabled:
                        result["thermostat"] = store.thermostat_points(result["start"], now, max(60, result["step"]))
                    # Earlier periods stop at the same point as the current one.
                    result["previous"] = [
                        store.history(name, earlier(name, now, n), gap)
                        for n in range(1, int(previous) + 1)
                    ]
                    self.reply_json(result)
            else:
                self.reply_json({"error": "not found"}, 404)

        def reply_csv(self, kind, range_name):
            now = int(time.time())
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="p1-{range_name}-{kind}"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            buffer = io.TextIOWrapper(self.wfile, encoding="utf-8", newline="", write_through=False)
            out = csv.writer(buffer)
            def stamp(ts):
                return datetime.fromtimestamp(ts).astimezone().isoformat()
            if kind == "readings.csv":
                out.writerow(["time", *FIELDS])
                for row in store.rows(bucket_edges(range_name, now)[0], now):
                    out.writerow([stamp(row["ts"]), *(row[c] for c in FIELDS)])
            else:
                prices = read_prices()
                units = {"import": "import_kwh", "export": "export_kwh", "gas": "gas_m3"}
                out.writerow(["start", "end", *units.values(), "import_eur", "export_eur", "gas_eur", "includes_time_not_recorded"])
                for item in store.history(range_name, now, max(120, poller.interval * 4))["usage"]:
                    euros = [cost(item, key, prices) for key in units]
                    out.writerow([stamp(item["t"]), stamp(min(item["end"], now)), *(item[key] for key in units),
                                  *("" if e is None else round(e, 4) for e in euros), "yes" if item["gap"] else "no"])
            buffer.flush()
            buffer.detach()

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
    if weather:
        def keep_temperatures():
            today = date.today()
            store.save_temperatures(weather.place, {d: v["temp"] for d, v in weather.days().items() if d < today})
        weather.on_data = keep_temperatures
    try:
        alerts = Alerts(store, config.get("alerts") or {}, time.time())
    except (TypeError, ValueError, AttributeError) as exc:
        parser.error(f"the alerts in config.json are not valid: {exc}")
    poller = Poller(f"http://{args.meter}/api/v1/data", args.interval, store, alerts)
    thermostat = thermostat_module.Thermostat(store)
    server.RequestHandlerClass = make_handler(store, poller, weather, thermostat)
    if thermostat.pairing and not thermostat_module.AVAILABLE:
        print("The thermostat is paired, but the package 'cryptography' is missing: pip install cryptography", flush=True)
    if thermostat.enabled:
        thermostat.start()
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
