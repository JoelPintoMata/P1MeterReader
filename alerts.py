"""Alerts for long high usage and for a meter that stops answering."""
import threading
import urllib.request
from collections import deque

WINDOW = 300  # seconds of import to average for the high usage alert


class Alerts:
    def __init__(self, store, config, now):
        self.store = store
        self.high_w = float(config.get("high_power_w", 5000))
        self.offline_s = 60 * float(config.get("offline_minutes", 5))
        # Optional address that gets each alert as a plain text POST. It can
        # hold a secret, so it is never shown on the page or in the log.
        self.url = config.get("url") or None
        self.recent = deque()
        self.last_ok = now
        self.failing_since = None
        self.active = {}  # kind -> text

    def check(self, now, power):
        """Call after every attempt; power is None when the meter did not answer."""
        if power is None:
            # Counted from the first failed attempt, so waking up a sleeping
            # computer does not raise an alert at once.
            self.failing_since = self.failing_since or now
            if self.offline_s and now - self.failing_since >= self.offline_s:
                minutes = int((now - self.failing_since) / 60)
                self.start(now, "offline", f"The meter has not answered for {minutes} minutes")
            return
        self.failing_since = None
        self.stop(now, "offline", "The meter answers again")
        if now - self.last_ok > 60:
            self.recent.clear()
        self.last_ok = now
        self.recent.append((now, power))
        while self.recent[0][0] < now - WINDOW:
            self.recent.popleft()
        if not self.high_w or now - self.recent[0][0] < WINDOW * 0.8:
            return
        average = sum(p for _, p in self.recent) / len(self.recent)
        if average >= self.high_w:
            self.start(now, "high", f"High usage: {average:.0f} W on average over 5 minutes")
        elif average < self.high_w * 0.9:  # some room, so it does not flip back and forth
            self.stop(now, "high", "Usage is back to normal")

    def start(self, now, kind, text):
        if kind not in self.active:
            self.active[kind] = text
            self.record(now, kind, text)

    def stop(self, now, kind, text):
        if self.active.pop(kind, None):
            self.record(now, kind, text)

    def record(self, now, kind, text):
        print(f"Alert: {text}", flush=True)
        self.store.add_alert(int(now), kind, text)
        if self.url:
            threading.Thread(target=self.send, args=(text,), daemon=True).start()

    def send(self, text):
        try:
            request = urllib.request.Request(self.url, data=text.encode(), headers={"Content-Type": "text/plain; charset=utf-8"})
            urllib.request.urlopen(request, timeout=10).close()
        except Exception as exc:
            print(f"Could not send the alert: {type(exc).__name__}", flush=True)
