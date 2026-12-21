"""Start the real app against the fake meter and check that the dashboard answers.

Uses a temporary home folder, so your own ~/.p1reader is never touched.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_meter  # noqa: E402

APP = Path(__file__).resolve().parent.parent / "p1reader" / "app.py"
CHANGELOG = APP.parent / "CHANGELOG.md"

# The HomeWizard file help is the only place where import/export (of files) may stay.
FILE_HELP = re.compile(r"<details><summary>Add older data from HomeWizard</summary>.*?</details>", re.DOTALL)
# Words for electricity that the page no longer shows. Code names such as "import",
# import_kwh or data-help="export" are not matched: they are not visible.
VISIBLE_JARGON = [
    re.compile(r"(?<![\w.$/-])(Import|Export)(ed|ing|s)?\b(?![_-])"),
    re.compile(r"\b(import|export)(ed|ing)\b"),
    re.compile(r"\b(you|is|more|average|per kWh) (import|export)\b"),
]


def jargon(page):
    """Every visible Import/Export word for electricity, outside the HomeWizard file help."""
    rest = FILE_HELP.sub("", page, count=1)
    return [m.group(0) for pattern in VISIBLE_JARGON for m in pattern.finditer(rest)]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.status, response.read()


class SmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meter = fake_meter.start()
        cls.home = tempfile.TemporaryDirectory()
        cls.port = free_port()
        env = {**os.environ, "HOME": cls.home.name, "USERPROFILE": cls.home.name}
        env.pop("P1_METER", None)
        cls.app = subprocess.Popen(
            [sys.executable, str(APP), "--meter", f"127.0.0.1:{cls.meter.server_port}",
             "--port", str(cls.port), "--interval", "1", "--location", "off"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                data = json.loads(get(cls.base + "/api/latest")[1])
                if data.get("reading"):
                    return
            except OSError:
                pass
            time.sleep(0.3)
        cls.tearDownClass()
        raise RuntimeError("The app did not store a reading within 20 seconds")

    @classmethod
    def tearDownClass(cls):
        cls.app.terminate()
        try:
            cls.app.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.app.kill()
        cls.meter.shutdown()
        cls.home.cleanup()

    def test_dashboard_page(self):
        status, body = get(self.base + "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<html", body.lower())

    def test_latest_reading_comes_from_the_meter(self):
        data = json.loads(get(self.base + "/api/latest")[1])
        self.assertEqual(data["reading"]["power_w"], 450.0)

    def test_home_assistant_endpoint(self):
        data = json.loads(get(self.base + "/api/home-assistant")[1])
        self.assertTrue(data["online"])
        self.assertEqual(data["alert"], "none")

    def test_csv_downloads(self):
        for path in ("/usage.csv?range=1h", "/readings.csv?range=1h", "/days.csv"):
            with self.subTest(path=path):
                status, _ = get(self.base + path)
                self.assertEqual(status, 200)

    def test_changelog_page(self):
        status, _ = get(self.base + "/changelog")
        self.assertEqual(status, 200)

    def page(self):
        return get(self.base + "/")[1].decode("utf-8")

    def test_no_import_export_words_for_electricity(self):
        self.assertEqual(jargon(self.page()), [])

    def test_jargon_check_finds_the_old_words(self):
        # So the check above cannot pass by matching nothing.
        old = '<option value="import">Import</option> Exporting now, "Imported in total", per kWh exported, ["Import kWh"'
        self.assertEqual(len(jargon(old)), 5)

    def test_homewizard_file_help_unchanged(self):
        help_text = FILE_HELP.search(self.page())
        self.assertIsNotNone(help_text)
        for words in ("Export graph data", "~/.p1reader/import", "imported ones", "you can export them",
                      "Export electricity and gas separately"):
            self.assertIn(words, help_text.group(0))

    def test_plain_words_on_the_page(self):
        page = self.page()
        for words in ('<option value="import">From the grid</option>', '<option value="export">Sent back</option>',
                      "Total from the grid", "Total sent back", '"Sending back now" : "From the grid now"',
                      '"From the grid kWh", "Sent back kWh"', 'name: "From the grid"', 'name: "Sent back"',
                      "per kWh from the grid", "per kWh sent back", "(below zero is sent back)"):
            with self.subTest(words=words):
                self.assertIn(words, page)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_power_label_below_and_at_zero(self):
        line = re.search(r'\$\("power-label"\)\.textContent = (.+?);', self.page()).group(1)
        script = f"for (const w of [-1, -0.4, 0, 0.4, 450, null]) {{ const r = {{ power_w: w }}; console.log({line}); }}"
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual(out[:6], ["Sending back now", "Sending back now", "From the grid now", "From the grid now",
                                   "From the grid now", "From the grid now"])

    def test_version_is_newest_changelog_entry(self):
        newest = re.search(r"^## (\S+)", CHANGELOG.read_text(encoding="utf-8"), re.MULTILINE).group(1)
        self.assertEqual(newest, "1.15.2")
        self.assertEqual(json.loads(get(self.base + "/api/latest")[1])["version"], newest)

    def test_csv_headers_unchanged(self):
        expected = {
            "/usage.csv?range=1h": "start,end,import_kwh,export_kwh,gas_m3,import_eur,export_eur,gas_eur,includes_time_not_recorded",
            "/readings.csv?range=1h": "time,power_w,l1_w,l2_w,l3_w,import_kwh,export_kwh,gas_m3,tariff,import_t1_kwh,import_t2_kwh,"
                                      "export_t1_kwh,export_t2_kwh,v1,v2,v3,a1,a2,a3,sags1,sags2,sags3,swells1,swells2,swells3,"
                                      "failures,long_failures",
            "/days.csv": "date,import_kwh,export_kwh,gas_m3,meter_import_kwh_at_start,meter_import_t1_kwh_at_start,"
                         "meter_import_t2_kwh_at_start,meter_export_kwh_at_start,meter_export_t1_kwh_at_start,"
                         "meter_export_t2_kwh_at_start,meter_gas_m3_at_start,outdoor_c,sunshine_kwh_m2",
        }
        for path, header in expected.items():
            with self.subTest(path=path):
                self.assertEqual(get(self.base + path)[1].decode("utf-8").splitlines()[0], header)

    def test_api_keys_unchanged(self):
        reading = json.loads(get(self.base + "/api/latest")[1])["reading"]
        for key in ("import_kwh", "export_kwh", "import_t1_kwh", "export_t1_kwh", "power_w"):
            self.assertIn(key, reading)
        data = json.loads(get(self.base + "/api/compare?by=month")[1])
        self.assertIsInstance(data, (dict, list))

    def test_only_listens_on_this_computer_by_default(self):
        # The dashboard has no login, so the default must stay 127.0.0.1.
        out = subprocess.run([sys.executable, str(APP), "--help"], capture_output=True, text=True).stdout
        self.assertIn("0.0.0.0", out)
        source = APP.read_text(encoding="utf-8")
        self.assertIn('"--host", default="127.0.0.1"', source)


if __name__ == "__main__":
    unittest.main()
