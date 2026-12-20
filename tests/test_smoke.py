"""Start the real app against the fake meter and check that the dashboard answers.

Uses a temporary home folder, so your own ~/.p1reader is never touched.
"""
import json
import os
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

ROOT = Path(__file__).resolve().parent.parent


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
            [sys.executable, str(ROOT / "app.py"), "--meter", f"127.0.0.1:{cls.meter.server_port}",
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

    def test_only_listens_on_this_computer_by_default(self):
        # The dashboard has no login, so the default must stay 127.0.0.1.
        out = subprocess.run([sys.executable, str(ROOT / "app.py"), "--help"], capture_output=True, text=True).stdout
        self.assertIn("0.0.0.0", out)
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('"--host", default="127.0.0.1"', source)


if __name__ == "__main__":
    unittest.main()
