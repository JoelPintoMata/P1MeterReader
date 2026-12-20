"""A pretend HomeWizard P1 meter, so the app can be tested without the real one.

Run it alone with: python3 tests/fake_meter.py 8399
Then start the app with: python3 p1reader/app.py --meter 127.0.0.1:8399
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

START = time.time()

TELEGRAM = """/ISk5\\2MT382-1000
1-0:99.97.0(2)(0-0:96.7.19)(261103120000W)(0000000240*s)(260712083000S)(0000000600*s)
!1234
"""


def reading():
    """Counters that go up a little every second, like a real meter."""
    seconds = time.time() - START
    return {
        "active_power_w": 450.0,
        "active_power_l1_w": 150.0,
        "active_power_l2_w": 150.0,
        "active_power_l3_w": 150.0,
        "total_power_import_kwh": 12000.0 + seconds * 0.000125,
        "total_power_export_kwh": 3000.0,
        "total_gas_m3": 4000.0 + seconds * 0.00001,
        "active_tariff": 2,
        "active_voltage_l1_v": 230.1,
        "active_current_l1_a": 0.7,
    }


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/v1/data":
            body, kind = json.dumps(reading()).encode(), "application/json"
        elif self.path == "/api/v1/telegram":
            body, kind = TELEGRAM.encode(), "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start(port=0):
    """Start in the background; returns the server, whose port is server.server_port."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    server = start(int(sys.argv[1]) if len(sys.argv) > 1 else 8399)
    print(f"Fake meter on 127.0.0.1:{server.server_port}. Stop with Ctrl+C.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
