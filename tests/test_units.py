"""Fast tests of single functions. They need no meter and no network."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "p1reader"))

import app  # noqa: E402
from alerts import Alerts  # noqa: E402
import history  # noqa: E402
import weather  # noqa: E402
import re  # noqa: E402
from datetime import date, timedelta  # noqa: E402

# Technical words for electricity that the page no longer shows (version 1.15.2).
JARGON = re.compile(r"\b(import|export)(ed|ing|s)?\b", re.IGNORECASE)
# The one sentence where "import" and "export" mean HomeWizard files, on purpose.
FILE_SENTENCE = "Import a HomeWizard export to compare sooner."


class FakeStore:
    def __init__(self):
        self.alerts = []

    def add_alert(self, ts, kind, text):
        self.alerts.append((ts, kind, text))


class AlertTests(unittest.TestCase):
    def test_offline_after_five_minutes(self):
        store = FakeStore()
        # Real clocks are never 0, and the app treats 0 as "not failing yet".
        alerts = Alerts(store, {}, now=1000)
        alerts.check(1000, None)
        alerts.check(1299, None)
        self.assertNotIn("offline", alerts.active)
        alerts.check(1300, None)
        self.assertIn("offline", alerts.active)
        alerts.check(1310, 100)
        self.assertNotIn("offline", alerts.active)
        self.assertEqual([kind for _, kind, _ in store.alerts], ["offline", "offline"])

    def test_high_usage_needs_most_of_the_window(self):
        alerts = Alerts(FakeStore(), {"high_power_w": 1000}, now=0)
        for t in range(0, 230, 10):
            alerts.check(t, 2000)
        self.assertNotIn("high", alerts.active)
        for t in range(230, 320, 10):
            alerts.check(t, 2000)
        self.assertIn("high", alerts.active)

    def test_zero_turns_alerts_off(self):
        alerts = Alerts(FakeStore(), {"high_power_w": 0, "offline_minutes": 0}, now=0)
        for t in range(0, 4000, 10):
            alerts.check(t, None if t < 2000 else 9000)
        self.assertEqual(alerts.active, {})


class CostTests(unittest.TestCase):
    prices = {"import_per_kwh": 0.30, "export_per_kwh": 0.10, "gas_per_m3": 1.40, "error": None}

    def test_single_rate(self):
        self.assertAlmostEqual(app.cost({"import": 10}, "import", self.prices), 3.0)
        self.assertAlmostEqual(app.cost({"gas": 2}, "gas", self.prices), 2.8)

    def test_split_rates_win_when_both_are_known(self):
        prices = {**self.prices, "import_t1_per_kwh": 0.20, "import_t2_per_kwh": 0.40}
        usage = {"import": 10, "import_t1": 4, "import_t2": 6}
        self.assertAlmostEqual(app.cost(usage, "import", prices), 4 * 0.20 + 6 * 0.40)

    def test_nothing_when_prices_are_broken(self):
        self.assertIsNone(app.cost({"import": 10}, "import", {"error": "broken"}))


class FailureLogTests(unittest.TestCase):
    def test_reads_summer_and_winter_times(self):
        telegram = "1-0:99.97.0(2)(0-0:96.7.19)(261103120000W)(0000000240*s)(260712083000S)(0000000600*s)\n"
        log = app.failure_log(telegram)
        self.assertEqual([item["seconds"] for item in log], [240, 600])
        self.assertGreater(log[0]["end"], log[1]["end"])

    def test_no_log_line(self):
        self.assertEqual(app.failure_log("/ISk5\n!1234\n"), [])


class PeakTests(unittest.TestCase):
    def test_quarter_needs_thirteen_minutes(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE readings (ts INTEGER PRIMARY KEY, import_kwh REAL)")
        # A full quarter at 2 kW, and a short one at 9 kW that must not count.
        db.executemany("INSERT INTO readings VALUES (?, ?)",
                       [(900 + t, 2 * t / 3600) for t in range(0, 900, 10)]
                       + [(1800 + t, 100 + 9 * t / 3600) for t in range(0, 300, 10)])
        peak = app.find_peak(db, 0, 10_000)
        self.assertEqual(peak["t"], 900)
        self.assertAlmostEqual(peak["w"], 2000, places=0)


def midnights_for(today, count, import_day=10.0, export_day=4.0):
    """Meter counters at midnight for the last `count` days, going up every day."""
    out = {}
    for n in range(count, -1, -1):
        day, i = today - timedelta(days=n), count - n
        out[day] = {"import_kwh": 1000 + i * import_day, "export_kwh": 500 + i * export_day, "gas_m3": 100 + i * 2.0}
    return out


class HistoryInsightWordsTests(unittest.TestCase):
    today = date(2026, 12, 20)

    def texts(self, midnights):
        return {item["key"]: item["text"] for item in history.insights(midnights, {}, self.today, None, [])}

    def test_plain_words_with_two_years_of_data(self):
        texts = self.texts(midnights_for(self.today, 800))
        for key, text in texts.items():
            with self.subTest(key=key):
                self.assertIsNone(JARGON.search(text), text)
        self.assertIn("kWh of electricity from the grid", texts["years"])
        self.assertIn("of electricity sent back", texts["years"])
        self.assertIn("kWh from the grid", texts["seasons"])
        self.assertIn("kWh sent back", texts["seasons"])
        self.assertIn("you sent back more than you took", texts["solar"])
        self.assertIn("On a weekend day you use 10.0 kWh from the grid on average", texts["week"])

    def test_empty_history_keeps_the_file_sentence(self):
        texts = self.texts({})
        self.assertIn(FILE_SENTENCE, texts["years"])
        for key, text in texts.items():
            with self.subTest(key=key):
                self.assertIsNone(JARGON.search(text.replace(FILE_SENTENCE, "")), text)

    def test_sent_back_more_than_taken(self):
        texts = self.texts(midnights_for(self.today, 30, import_day=2.0, export_day=6.0))
        self.assertIn("On 30 of those days you sent back more than you took.", texts["solar"])

    def test_sunshine_line_uses_plain_words(self):
        # Sent back = 2 kWh per kWh/m² of sun, with sun from 0.5 to 4.5 kWh/m².
        midnights, sky, total = {}, {}, 500.0
        for n in range(40, -1, -1):
            day = self.today - timedelta(days=n)
            sun = 0.5 + (n % 9) * 0.5
            sky[day] = {"sun": sun, "temp": 5.0}
            midnights[day] = {"import_kwh": 1000 + (40 - n) * 10.0, "export_kwh": total, "gas_m3": 100 + (40 - n) * 2.0}
            total += 2 * sun  # what is sent back on this day shows at the next midnight
        out = {i["key"]: i["text"] for i in history.insights(midnights, sky, self.today, None, [])}
        self.assertIn("kWh more sent back a day", out["solar"])
        for key, text in out.items():
            with self.subTest(key=key):
                self.assertIsNone(JARGON.search(text.replace(FILE_SENTENCE, "")), text)


class FakeWeather:
    def __init__(self, sun):
        self.data = {"current": {"shortwave_radiation": sun}}

    def days(self):
        return {}


class WeatherInsightWordsTests(unittest.TestCase):
    now = 1_800_000_000

    def first(self, sun, power):
        return weather.insights(FakeWeather(sun), {"ts": self.now, "power_w": power}, {}, self.now)

    def test_sending_back_in_the_dark(self):
        self.assertTrue(self.first(10, -120)[0].endswith("You are sending back 120 W."))

    def test_sending_back_in_the_sun(self):
        self.assertEqual(self.first(300, -120)[0], "Sunlight is 300 W/m² and you are sending back 120 W, so you have power to spare.")

    def test_from_the_grid_in_the_sun(self):
        self.assertEqual(self.first(300, 300)[0],
                         "Sunlight is 300 W/m², but you are still using 300 W from the grid: the house uses more than it generates.")

    def test_zero_watts_counts_as_from_the_grid(self):
        self.assertIn("using 0 W from the grid", self.first(300, 0)[0])

    def test_no_reading_or_old_reading_gives_no_flow_sentence(self):
        out = weather.insights(FakeWeather(300), None, {}, self.now)
        self.assertFalse(any("W/m²" in line for line in out))
        out = weather.insights(FakeWeather(300), {"ts": self.now - 600, "power_w": 300}, {}, self.now)
        self.assertFalse(any("W/m²" in line for line in out))

    def test_no_jargon_in_any_sentence(self):
        for sun, power in ((10, -5), (10, 5), (300, -5), (300, 5), (300, None)):
            for line in self.first(sun, power):
                with self.subTest(line=line):
                    self.assertIsNone(JARGON.search(line), line)
        self.assertIn("gas or electricity sent back need", " ".join(self.first(300, None)))

    def test_weather_links_use_plain_words(self):
        start = date(2026, 6, 1)
        sky = {start + timedelta(days=n): {"temp": 10.0 + n % 5, "sun": 1.0 + n % 4} for n in range(20)}
        weak = FakeWeather(300)
        weak.days = lambda: sky
        linked = {d: {"gas": 5 - 0.3 * w["temp"], "export": 2 * w["sun"]} for d, w in sky.items()}
        flat = {d: {"gas": 1.0, "export": 3.0 + (d.day % 3)} for d in sky}
        good = weather.insights(weak, None, linked, self.now)
        self.assertTrue(any("kWh more sent back a day" in line for line in good), good)
        bad = weather.insights(weak, None, flat, self.now)
        self.assertTrue(any("electricity sent back and sunshine" in line for line in bad), bad)
        for line in good + bad:
            with self.subTest(line=line):
                self.assertIsNone(JARGON.search(line), line)


if __name__ == "__main__":
    unittest.main()
