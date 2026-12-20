"""Fast tests of single functions. They need no meter and no network."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "p1reader"))

import app  # noqa: E402
from alerts import Alerts  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
