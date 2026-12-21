"""Long-term history: import HomeWizard exports, compare periods, find insights.

Everything here works on the meter readings at midnight. The meter's counters
only go up, so the usage of a day is the difference between two midnights, and
a month or year stays right even if readings inside it are missing.
"""
import csv
import threading
import time
from datetime import date, datetime, timedelta

from weather import BASE, fit

KINDS = {
    "import": "import_kwh", "import_t1": "import_t1_kwh", "import_t2": "import_t2_kwh",
    "export": "export_kwh", "export_t1": "export_t1_kwh", "export_t2": "export_t2_kwh",
    "gas": "gas_m3",
}
MAIN = ("import", "export", "gas")
MIN_DAYS = 7  # days needed on both sides before a comparison says anything

# Column in a HomeWizard export -> stored counter. Other columns are ignored.
COLUMNS = {
    "import t1 kwh": "import_t1_kwh", "import t2 kwh": "import_t2_kwh",
    "export t1 kwh": "export_t1_kwh", "export t2 kwh": "export_t2_kwh",
    "import kwh": "import_kwh", "export kwh": "export_kwh",
    "total gas used": "gas_m3", "gas m3": "gas_m3", "gas m³": "gas_m3",
}


# --- Importing -------------------------------------------------------------

def parse_export(lines):
    """Rows of (timestamp, {counter: value}) from a HomeWizard CSV export."""
    reader = csv.reader(lines)
    header = [name.strip().lstrip("\ufeff").lower() for name in next(reader, [])]
    known = {i: COLUMNS[name] for i, name in enumerate(header) if name in COLUMNS}
    if not header or header[0] != "time" or not known:
        raise ValueError("this is not a HomeWizard export of a P1 meter: expected the columns "
                         "'time' and 'Import T1 kWh' or 'Total gas used'")
    rows, last = [], 0
    for number, row in enumerate(reader, 2):
        if not row or not row[0].strip():
            continue
        try:
            moment = datetime.fromisoformat(row[0].strip())
            values = {column: float(row[i]) for i, column in known.items()
                      if i < len(row) and row[i].strip().lower() not in ("", "null")}
        except ValueError:
            raise ValueError(f"line {number} could not be read") from None
        ts = int(moment.timestamp())
        if ts <= last:  # the hour that comes twice when summer time ends
            ts = int(moment.replace(fold=1).timestamp())
        last = max(last, ts)
        for kind in ("import", "export"):
            parts = [values.get(f"{kind}_t{n}_kwh") for n in (1, 2)]
            if None not in parts:
                values[f"{kind}_kwh"] = round(sum(parts), 3)
        if values:
            rows.append((ts, values))
    if not rows:
        raise ValueError("there are no meter readings in this file")
    return rows


def check_same_meter(rows, first):
    """An export of another meter would spoil the history, so compare with the first own reading."""
    if not first:
        raise ValueError("there are no readings of your meter yet to compare with")
    for column in ("import_kwh", "export_kwh", "gas_m3"):
        if first.get(column) is None:
            continue
        before = [v[column] for ts, v in rows if ts <= first["ts"] and column in v]
        after = [v[column] for ts, v in rows if ts > first["ts"] and column in v]
        if before and max(before) > first[column] + 0.01 or after and min(after) < first[column] - 0.01:
            raise ValueError("the meter readings do not fit your own meter, so nothing was imported. "
                             "Is it an export of another meter?")


class Importer(threading.Thread):
    """Reads HomeWizard exports that are put in the import folder. The files stay there."""

    def __init__(self, folder, store):
        super().__init__(daemon=True)
        self.folder, self.store = folder, store
        self.seen, self.files = {}, {}

    def scan(self):
        present = {p.name: p for p in sorted(self.folder.glob("*")) if p.suffix.lower() == ".csv" and p.is_file()}
        self.files = {name: info for name, info in self.files.items() if name in present}
        for name, path in present.items():
            stat = path.stat()
            mark = (stat.st_size, stat.st_mtime)
            # Wait until a file that is being copied stops changing.
            if self.seen.get(name) == mark or time.time() - stat.st_mtime < 3:
                continue
            try:
                with path.open(encoding="utf-8-sig", newline="") as lines:
                    rows = parse_export(lines)
                check_same_meter(rows, self.store.first())
                self.store.add_imported(rows)
                self.files[name] = {"name": name, "rows": len(rows), "start": rows[0][0], "end": rows[-1][0], "error": None}
                print(f"Imported {len(rows)} readings from {name}", flush=True)
            except (ValueError, OSError, csv.Error) as exc:
                if not self.store.first():
                    continue  # the first reading of the meter is on its way: try again
                self.files[name] = {"name": name, "error": str(exc)}
                print(f"Could not import {name}: {exc}", flush=True)
            self.seen[name] = mark

    def run(self):
        while True:
            try:
                self.folder.mkdir(exist_ok=True)
                self.scan()
            except Exception as exc:  # the dashboard works without imports
                print(f"Could not look for exports: {exc}", flush=True)
            time.sleep(15)


# --- Days and periods ------------------------------------------------------

def usage_between(midnights, start, end):
    """Usage between two dates per counter, with the number of days it covers.

    Only counts stretches between two known midnights inside the period."""
    total, covered = dict.fromkeys(KINDS), dict.fromkeys(KINDS, 0)
    previous, day = {}, start
    while day <= end:
        values = midnights.get(day)
        if values:
            for kind, column in KINDS.items():
                value = values.get(column)
                if value is None:
                    continue
                if kind in previous:
                    from_day, from_value = previous[kind]
                    # A counter that goes down means the meter was replaced.
                    if value >= from_value:
                        total[kind] = (total[kind] or 0) + value - from_value
                        covered[kind] += (day - from_day).days
                previous[kind] = (day, value)
        day += timedelta(days=1)
    return total, covered


def daily(midnights):
    """date -> usage, for days with a known reading at both ends."""
    days = {}
    for day, before in midnights.items():
        after = midnights.get(day + timedelta(days=1))
        if after:
            use = {}
            for kind, column in KINDS.items():
                a, b = before.get(column), after.get(column)
                use[kind] = round(b - a, 3) if a is not None and b is not None and b >= a else None
            if any(value is not None for value in use.values()):
                days[day] = use
    return days


def year_earlier(day, by):
    """The day to compare with: the same date, or for weeks the same weekday."""
    if by == "week":
        return day - timedelta(days=364)
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return None


SEASONS = ("Spring", "Summer", "Autumn", "Winter")


def add_months(day, count):
    month = day.year * 12 + day.month - 1 + count
    return date(month // 12, month % 12 + 1, 1)


def period_of(day, by):
    """(series, slot, start, end, label) of the period that a day is in; end is exclusive."""
    if by == "day":
        return day.year, day.day, day, day + timedelta(days=1), f"{day.day} {day:%B %Y}"
    if by == "week":
        year, week, weekday = day.isocalendar()
        start = day - timedelta(days=weekday - 1)
        return year, week, start, start + timedelta(days=7), f"Week {week}, {year}"
    if by == "month":
        start = day.replace(day=1)
        return day.year, day.month, start, add_months(start, 1), f"{day:%B %Y}"
    if by == "season":
        # Meteorological seasons. Winter belongs to the year it starts in.
        start = add_months(day.replace(day=1), -(day.month % 3))
        season = (start.month - 3) // 3
        name = f"{start.year}–{(start.year + 1) % 100:02d}" if season == 3 else str(start.year)
        return start.year, season + 1, start, add_months(start, 3), f"{SEASONS[season]} {name}"
    return day.year, 1, date(day.year, 1, 1), date(day.year + 1, 1, 1), str(day.year)


def compare(midnights, sky, today, by, month=None):
    """Usage per period, newest first, each with the same days a year earlier."""
    days, found = daily(midnights), {}
    for day in midnights:
        if day < today and (by != "day" or day.month == (month or today.month)):
            series, slot, start, end, label = period_of(day, by)
            found[start] = (series, slot, end, label)
    result = []
    for start, (series, slot, end, label) in sorted(found.items(), reverse=True):
        stop = min(end, today)
        total, covered = usage_between(midnights, start, stop)
        if not any(covered.values()):
            continue
        dates = [start + timedelta(days=n) for n in range((stop - start).days)]
        weather = [sky[d] for d in dates if d in sky]
        warmth = [w["temp"] for w in weather if w["temp"] is not None]
        earlier = {}
        for kind in MAIN:
            pairs = matched(days, dates, kind, by)
            if pairs:
                earlier[kind] = {"days": len(pairs), "now": sum(a for _, a, _ in pairs), "then": sum(b for _, _, b in pairs)}
        result.append({
            "series": series, "slot": slot, "label": label, "start": start.isoformat(), "end": end.isoformat(),
            "running": end > today, "length": (end - start).days, "days": covered,
            "totals": {kind: None if value is None else round(value, 3) for kind, value in total.items()},
            "temp": sum(warmth) / len(warmth) if warmth else None, "earlier": earlier,
        })
    return result


def matched(days, dates, kind, by="month"):
    """(date, usage, usage a year earlier) for the dates that are known in both years."""
    pairs = []
    for day in dates:
        then = year_earlier(day, by)
        a, b = days.get(day, {}).get(kind), days.get(then, {}).get(kind) if then else None
        if a is not None and b is not None:
            pairs.append((day, a, b))
    return pairs


# --- Insights --------------------------------------------------------------

def percent(now, then):
    change = round((now / then - 1) * 100)
    return "the same as" if change == 0 else f"{abs(change)}% {'more' if change > 0 else 'less'} than"


def euros(value):
    return f"{'−' if value < 0 else ''}€{abs(value):,.0f}"


def night_load(night):
    """Average import in watts between 01:00 and 05:00, the middle one of the last nights."""
    values = sorted(night)
    return values[len(values) // 2] if len(values) >= 5 else None


def insights(midnights, sky, today, prices, nights):
    """What the history shows, as short texts. Each one also says when it lacks data."""
    days = daily(midnights)
    prices = prices if prices and not prices.get("error") else None
    out, yesterday = [], today - timedelta(days=1)

    def add(key, title, text, ready=True):
        out.append({"key": key, "title": title, "text": text, "ready": ready})

    # This year against last year, over days that are known in both.
    def versus(dates):
        parts, count = [], 0
        for kind, name, unit in (("import", "electricity from the grid", "kWh"), ("export", "electricity sent back", "kWh"), ("gas", "gas", "m³")):
            pairs = matched(days, dates, kind)
            now, then = sum(p[1] for p in pairs), sum(p[2] for p in pairs)
            if len(pairs) >= MIN_DAYS and then > 0:
                count = max(count, len(pairs))
                parts.append(f"{now:,.0f} {unit} of {name}, {percent(now, then)} a year earlier ({then:,.0f})")
        return parts, count
    month, count = versus([today - timedelta(days=n) for n in range(1, 31)])
    if month:
        text = [f"Last 30 days, over the {count} days known in both years: {'; '.join(month)}."]
        year, count = versus([date(today.year, 1, 1) + timedelta(days=n) for n in range((today - date(today.year, 1, 1)).days)])
        if year and count > 30:
            text.append(f"This year so far, over {count} days: {'; '.join(year)}.")
        pairs = [(d, a, b) for d, a, b in matched(days, [today - timedelta(days=n) for n in range(1, 31)], "gas")
                 if temp(sky, d) is not None and temp(sky, year_earlier(d, "month")) is not None]
        cold = sum(max(0, BASE - temp(sky, d)) for d, _, _ in pairs)
        cold_then = sum(max(0, BASE - temp(sky, year_earlier(d, "month"))) for d, _, _ in pairs)
        if len(pairs) >= MIN_DAYS and min(cold, cold_then) >= 3 * len(pairs):
            now, then = sum(a for _, a, _ in pairs) / cold, sum(b for _, _, b in pairs) / cold_then
            if then:
                text.append(f"Corrected for the weather, you used {percent(now, then)} a year earlier in gas "
                            f"({now:.2f} against {then:.2f} m³ per degree below {BASE} °C).")
        add("years", "This year against last year", " ".join(text))
    else:
        first = min(midnights) if midnights else today
        add("years", "This year against last year",
            f"This needs {MIN_DAYS} days that are known in two years. Your history starts on {first.day} {first:%B %Y}. "
            "Import a HomeWizard export to compare sooner.", False)

    # Average day per season.
    seasons = {}
    for day, use in days.items():
        if day <= yesterday:
            seasons.setdefault(period_of(day, "season")[1], []).append(use)
    def mean(uses, kind):
        values = [u[kind] for u in uses if u[kind] is not None]
        return sum(values) / len(values) if len(values) >= 14 else None
    lines = []
    for slot in sorted(seasons):
        parts = [f"{mean(seasons[slot], kind):.1f} {unit}" for kind, unit in (("import", "kWh from the grid"), ("export", "kWh sent back"), ("gas", "m³ of gas"))
                 if mean(seasons[slot], kind) is not None]
        if parts:
            lines.append(f"{SEASONS[slot - 1]}: {', '.join(parts)}")
    if len(lines) > 1:
        add("seasons", "An average day per season", ". ".join(lines) + ".")
    else:
        add("seasons", "An average day per season", (lines[0] + " on an average day. " if lines else "") +
            "Comparing seasons needs at least 14 days in two of them.", False)

    # Solar. The meter only sees what is left over, not what the panels make.
    recent = [days[d] for d in (today - timedelta(days=n) for n in range(1, 366)) if d in days]
    flows = [(u["import"], u["export"]) for u in recent if u["import"] is not None and u["export"] is not None]
    if len(flows) >= MIN_DAYS:
        taken, given = sum(a for a, _ in flows), sum(b for _, b in flows)
        plus = sum(b > a for a, b in flows)
        text = [f"Over the last {len(flows)} known days you took {taken:,.0f} kWh from the grid and sent back {given:,.0f} kWh. "
                f"On {plus} of those days you sent back more than you took."]
        pairs = [(sky[d]["sun"], days[d]["export"]) for d in days if d in sky and sky[d]["sun"] is not None and days[d]["export"] is not None]
        line = fit(pairs) if len(pairs) >= 14 and max(x for x, _ in pairs) - min(x for x, _ in pairs) >= 1.5 else None
        if line and line[1] >= 0.5:
            text.append(f"Each extra kWh/m² of sunshine went with about {line[0]:.1f} kWh more sent back a day.")
        elif len(pairs) >= 14:
            text.append("The days so far are too alike in sunshine, or too dark, to say what sun adds.")
        text.append("What your panels make and you use directly is not in here: the meter cannot see it.")
        add("solar", "Solar against consumption", " ".join(text))
    else:
        add("solar", "Solar against consumption", f"This needs {MIN_DAYS} full days. You have {len(flows)}.", False)

    # Gas and the weather, and what that means for a normal year.
    if sky:
        pairs = [(max(0.0, BASE - temp(sky, d)), days[d]["gas"]) for d in days
                 if d >= today - timedelta(days=365) and days[d]["gas"] is not None and temp(sky, d) is not None]
        heated = [p for p in pairs if p[0] > 0]
        wide = len(heated) >= 14 and max(x for x, _ in heated) - min(x for x, _ in heated) >= 4
        line = fit(heated) if wide else None
        if line and line[0] > 0 and line[1] >= 0.5:
            slope = line[0]
            base = max(0.0, sum(y for _, y in heated) / len(heated) - slope * sum(x for x, _ in heated) / len(heated))
            text = [f"Each degree colder outside goes with about {slope:.2f} m³ more gas a day, plus {base:.1f} m³ a day "
                    f"whatever the weather, such as hot water and cooking (over {len(heated)} days)."]
            past = [temp(sky, today - timedelta(days=n)) for n in range(1, 365 * 3 + 1)]
            past = [t for t in past if t is not None]
            if len(past) >= 360:
                degrees = sum(max(0.0, BASE - t) for t in past) / len(past) * 365
                year = slope * degrees + base * 365
                cost = f", or {euros(year * prices['gas_per_m3'])} at your gas price" if prices else ""
                text.append(f"In a year with the weather of the last {round(len(past) / 365)} years that would be roughly {year:,.0f} m³{cost}. "
                            "It becomes more reliable with more months of readings.")
            add("gas", "Gas against the weather", " ".join(text))
        else:
            add("gas", "Gas against the weather", f"This needs 14 days with gas readings and at least 4 degrees between the warmest and coldest. "
                f"You have {len(heated)} days" + (", but they do not show a clear link yet." if wide else "."), False)

    load = night_load(nights)
    if load is not None:
        year = load * 8.76
        cost = f", about {euros(year * prices['import_per_kwh'])} at your price" if prices else ""
        add("night", "What always runs", f"Between 01:00 and 05:00 your home takes about {load:.0f} W from the grid, the middle value of the last "
            f"{len(nights)} known nights. Running all year, that is {year:,.0f} kWh{cost}. It is mostly things that are always on, such as the fridge, router and standby.")
    else:
        add("night", "What always runs", f"This needs 5 nights with readings. You have {len(nights)}.", False)

    last = [(d, days[d]["import"]) for d in (today - timedelta(days=n) for n in range(1, 92)) if d in days and days[d]["import"] is not None]
    free, work = [v for d, v in last if d.weekday() >= 5], [v for d, v in last if d.weekday() < 5]
    if len(free) >= 4 and len(work) >= 8 and sum(work):
        a, b = sum(free) / len(free), sum(work) / len(work)
        add("week", "Weekends and weekdays", f"On a weekend day you use {a:.1f} kWh from the grid on average, {percent(a, b)} on a weekday ({b:.1f} kWh). "
            f"This is over {len(free)} weekend days and {len(work)} weekdays in the last three months.")
    else:
        add("week", "Weekends and weekdays", f"This needs 4 weekend days and 8 weekdays. You have {len(free)} and {len(work)}.", False)
    return out


def temp(sky, day):
    return sky[day]["temp"] if day in sky else None


def scatter(midnights, sky, today, limit=730):
    """Gas and outdoor temperature per day, for the graph."""
    return [{"date": d.isoformat(), "temp": temp(sky, d), "gas": use["gas"]} for d, use in sorted(daily(midnights).items())
            if d >= today - timedelta(days=limit) and use["gas"] is not None and temp(sky, d) is not None]
