"""Fetch weather from Open-Meteo (free, no key) and relate it to the readings."""
import json
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta

MIN_DAYS = 7  # full days of readings needed before looking for a pattern


class Weather(threading.Thread):
    def __init__(self, latitude, longitude):
        super().__init__(daemon=True)
        self.place = f"{latitude:.2f}, {longitude:.2f}"
        self.where = f"latitude={latitude:.2f}&longitude={longitude:.2f}"
        self.asked, self.next_archive = None, 0
        self.url = (
            f"https://api.open-meteo.com/v1/forecast?{self.where}"
            "&current=temperature_2m,cloud_cover,shortwave_radiation,wind_speed_10m"
            "&hourly=temperature_2m,shortwave_radiation"
            "&past_days=92&forecast_days=2&timeformat=unixtime&timezone=auto"
        )
        self.data = None
        self.on_data = None  # called after each successful update
        self.error = None

    def run(self):
        while True:
            try:
                with urllib.request.urlopen(self.url, timeout=20) as response:
                    self.data = json.load(response)
                self.error = None
                if self.on_data:
                    self.on_data()
            except Exception as exc:  # the dashboard works without weather
                self.error = str(exc) or type(exc).__name__
            time.sleep(120 if self.error else 900)

    def archive_due(self, first):
        """Ask for the same past days at most every 6 hours, as some may never come."""
        if first == self.asked and time.monotonic() < self.next_archive:
            return False
        self.asked, self.next_archive = first, time.monotonic() + 6 * 3600
        return True

    def archive(self, first, last):
        """Temperature and sunshine per day from Open-Meteo's archive, which goes back to 1940."""
        url = (f"https://archive-api.open-meteo.com/v1/archive?{self.where}&start_date={first}&end_date={last}"
               "&daily=temperature_2m_mean,shortwave_radiation_sum&timezone=auto")
        with urllib.request.urlopen(url, timeout=60) as response:
            daily = json.load(response)["daily"]
        # The archive gives sunshine in MJ/m².
        return {date.fromisoformat(day): {"temp": temp, "sun": sun / 3.6}
                for day, temp, sun in zip(daily["time"], daily["temperature_2m_mean"], daily["shortwave_radiation_sum"])
                if temp is not None and sun is not None}

    def days(self):
        """Local date -> mean temperature (°C) and sunshine energy (kWh/m²)."""
        hourly, days = self.data["hourly"], {}
        for t, temp, sun in zip(hourly["time"], hourly["temperature_2m"], hourly["shortwave_radiation"]):
            if temp is not None and sun is not None:
                # Sunshine is the average of the hour before t.
                days.setdefault(datetime.fromtimestamp(t).date(), []).append((temp, sun))
        return {
            day: {"temp": sum(v[0] for v in values) / len(values), "sun": sum(v[1] for v in values) / 1000}
            for day, values in days.items() if len(values) >= 23
        }


def fit(pairs):
    """Least squares slope and correlation, or None without any spread."""
    n = len(pairs)
    mx, my = sum(x for x, _ in pairs) / n, sum(y for _, y in pairs) / n
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    if not sxx or not syy:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    return sxy / sxx, sxy / (sxx * syy) ** 0.5


BASE = 18  # °C; above this, a home is assumed to need no heating
MIN_HEATING_DAYS = 3
USEFUL_KWH = 8.8  # heat from burning a cubic metre of Dutch natural gas, roughly


def heating(usage, temperatures, today, indoor=None):
    """Gas per degree-day: gas divided by the degrees the day was below 18 °C.

    usage is date -> {"gas": m³} for full days, temperatures is date -> °C."""
    known = {}
    for day, use in usage.items():
        if use["gas"] is not None and day in temperatures:
            known[day] = {"gas": use["gas"], "temp": temperatures[day], "degrees": max(0.0, BASE - temperatures[day])}
            if indoor and day in indoor:
                known[day]["indoor"] = indoor[day]["temp"]
                known[day]["hours"] = indoor[day]["hours"]

    def ratio(days):
        days = [known[d] for d in days if d in known]
        degrees = sum(d["degrees"] for d in days)
        if len(days) < MIN_HEATING_DAYS or degrees < 3 * len(days):
            return None  # too few days, or too mild to say anything about heating
        return {"value": sum(d["gas"] for d in days) / degrees, "days": len(days),
                "temp": sum(d["temp"] for d in days) / len(days)}

    def back(first, last):
        return [today - timedelta(days=n) for n in range(first, last + 1)]

    result = {"days_known": len(known), "days_needed": MIN_HEATING_DAYS, "days": [], "months": [], "fit": None,
              "last7": ratio(back(1, 7)), "previous7": ratio(back(8, 14)), "indoor7": None}
    # With a thermostat: the same, but with the real difference between indoors
    # and outdoors instead of a fixed 18 °C.
    measured = [known[d] for d in back(1, 7) if d in known and "indoor" in known[d]]
    difference = sum(max(0.0, d["indoor"] - d["temp"]) for d in measured)
    if len(measured) >= MIN_HEATING_DAYS and difference >= 3 * len(measured):
        hours = [d["hours"] for d in measured if d.get("hours") is not None]
        result["indoor7"] = {"value": sum(d["gas"] for d in measured) / difference, "days": len(measured),
                             "indoor": sum(d["indoor"] for d in measured) / len(measured),
                             "hours": sum(hours) / len(hours) if hours else None}
    recent = [d for d in back(1, 30) if d in known]
    if recent:
        day = min(recent)
        while day < today:
            item = known.get(day)
            rolling = ratio([day - timedelta(days=n) for n in range(7)])
            result["days"].append({
                "date": day.isoformat(), "gas": item and item["gas"], "temp": item and item["temp"],
                "value": item["gas"] / item["degrees"] if item and item["degrees"] >= 3 else None,
                "rolling": rolling and rolling["value"],
                "indoor": item and item.get("indoor"), "hours": item and item.get("hours"),
            })
            day += timedelta(days=1)

    months = {}
    for day in known:
        months.setdefault((day.year, day.month), []).append(day)
    for (year, month), days in sorted(months.items(), reverse=True):
        value = ratio(days) if len(days) >= 7 else None
        if value:
            result["months"].append({"month": f"{year}-{month:02d}", **value})

    # Separate heating from hot water and cooking: the slope is the gas that
    # comes with each degree, the rest is used whatever the weather.
    pairs = [(known[d]["degrees"], known[d]["gas"]) for d in back(1, 60) if d in known and known[d]["degrees"] > 0]
    if len(pairs) >= 14 and max(x for x, _ in pairs) - min(x for x, _ in pairs) >= 4:
        line = fit(pairs)
        if line and line[1] >= 0.6 and line[0] > 0:
            slope = line[0]
            base = sum(y for _, y in pairs) / len(pairs) - slope * sum(x for x, _ in pairs) / len(pairs)
            result["fit"] = {"slope": slope, "base": max(0.0, base), "days": len(pairs),
                             "watts": slope * USEFUL_KWH * 1000 / 24}
    return result


def insights(weather, reading, full_days, now):
    """Plain sentences; nothing is claimed that the data does not show."""
    current, out = weather.data["current"], []
    sun, power = current["shortwave_radiation"], (reading or {}).get("power_w")
    if power is not None and now - reading["ts"] < 300:
        flow = f"sending back {-power:.0f} W" if power < 0 else f"using {power:.0f} W from the grid"
        if sun < 50:
            out.append(f"There is almost no sunlight ({sun:.0f} W/m²), so solar panels would add little. You are {flow}.")
        elif power < 0:
            out.append(f"Sunlight is {sun:.0f} W/m² and you are {flow}, so you have power to spare.")
        else:
            out.append(f"Sunlight is {sun:.0f} W/m², but you are still {flow}: the house uses more than it generates.")

    days = weather.days()
    today = datetime.fromtimestamp(now).date()
    later = [d for d in sorted(days) if d > today]
    if today in days and later:
        a, b = days[today], days[later[0]]
        change = b["temp"] - a["temp"]
        if abs(change) < 1:
            text = f"Tomorrow is about as warm as today ({b['temp']:.0f} °C on average)"
        else:
            text = (f"Tomorrow is {abs(change):.0f} °C {'warmer' if change > 0 else 'colder'} than today "
                    f"({b['temp']:.0f} °C on average), so heating should need {'less' if change > 0 else 'more'}")
        out.append(f"{text}. Expected sunshine is {b['sun']:.1f} kWh/m², against {a['sun']:.1f} today.")

    matched = [(days[d], use) for d, use in full_days.items() if d in days]
    if len(matched) < MIN_DAYS:
        out.append(f"Links between weather and daily gas or electricity sent back need {MIN_DAYS} full days of readings. "
                   f"You have {len(matched)} so far.")
        return out
    for key, factor, sign, good, bad in (
        ("gas", "temp", -1, "Each degree colder went with about {:.2f} m³ more gas a day", "gas use and temperature"),
        ("export", "sun", 1, "Each extra kWh/m² of sunshine went with about {:.1f} kWh more sent back a day", "electricity sent back and sunshine"),
    ):
        pairs = [(w[factor], use[key]) for w, use in matched if use[key] is not None]
        result = fit(pairs) if len(pairs) >= MIN_DAYS else None
        if result and result[1] * sign >= 0.5:
            out.append(good.format(abs(result[0])) + f" (over {len(pairs)} days, correlation {abs(result[1]):.2f}).")
        else:
            out.append(f"No clear link between {bad} in the last {len(pairs)} full days.")
    return out
