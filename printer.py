"""Print progress of a Bambu Lab printer in your home network - READ ONLY.

Only listens to the printer's status channel. Nothing is ever sent to the printer:
publish() is blocked. No Bambu account and no cloud, only the three values in config.json.
"""
import json
import logging
import ssl
import threading
import time
import uuid
from dataclasses import dataclass

import paho.mqtt.client as mqtt

log = logging.getLogger("monitor")
RUNNING = ("PREPARE", "SLICING", "RUNNING", "PAUSE")


@dataclass
class Druck:
    name: str
    zustand: str           # druckt = printing, fertig = done, fehler = failed
    seit: float            # seconds since the end
    anteil: float | None   # 0..1, None = unknown
    rest: float | None     # seconds


class PrinterReader:
    def __init__(self, ip, serial, code, done_minutes=10, port=8883):
        self.ip, self.serial, self.port, self.done = ip, serial, port, done_minutes * 60
        self.lock = threading.Lock()
        self.state, self.changed, self.end, self.message = {}, 0, None, ""
        self.client = c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"desk-monitor-{uuid.uuid4().hex[:8]}",
                                      protocol=mqtt.MQTTv311)

        def blocked(*_args, **_kwargs):
            raise PermissionError("Desk Monitor never sends anything to the printer.")

        c.publish = blocked
        c.username_pw_set("bblp", code)
        c.tls_set(cert_reqs=ssl.CERT_NONE)  # the printer uses its own certificate
        c.tls_insecure_set(True)
        c.on_connect, c.on_disconnect, c.on_message = self._connected, self._disconnected, self._message
        c.reconnect_delay_set(min_delay=5, max_delay=120)

    def start(self):
        self.client.connect_async(self.ip, self.port, keepalive=60)
        self.client.loop_start()

    def stop(self):
        self.client.disconnect()
        self.client.loop_stop()

    def _say(self, text):
        if text != self.message:
            self.message = text
            log.info(text)

    def _connected(self, client, _userdata, _flags, reason, _props=None):
        if reason.is_failure:
            return self._say(f"Printer refused the connection ({reason}). Check printer_access_code.")
        client.subscribe(f"device/{self.serial}/report")
        self._say("Printer connected (read only).")

    def _disconnected(self, _client, _userdata, _flags, _reason, _props=None):
        with self.lock:
            self.state = {}  # could be outdated by the time it is back

    def _message(self, _client, _userdata, msg):
        try:
            p = json.loads(msg.payload).get("print")
        except (ValueError, AttributeError):
            return
        if isinstance(p, dict):
            self.feed(p, time.time())

    def feed(self, p, now):
        """The printer reports only what has changed, so collect it."""
        with self.lock:
            before, between = self.state.get("gcode_state"), self._between()
            self.state |= {k: p[k] for k in ("gcode_state", "mc_percent", "mc_remaining_time", "subtask_name") if k in p}
            self.changed = now
            after = self.state.get("gcode_state")
            if after in ("FINISH", "FAILED") and before != after and (before in RUNNING or (before is None and between)):
                self.end = now, after, self.state.get("subtask_name") or "Print"
            elif after in RUNNING:
                self.end = None

    def _between(self):
        percent = self.state.get("mc_percent")
        return isinstance(percent, (int, float)) and 0 < percent < 100

    def druck(self, now=None):
        """The running or just finished print, otherwise None."""
        now = now or time.time()
        with self.lock:
            s, state = self.state, self.state.get("gcode_state")
            if self.end and now - self.end[0] < self.done:
                failed = self.end[1] == "FAILED"
                return Druck(self.end[2], "fehler" if failed else "fertig", now - self.end[0], None if failed else 1, 0)
            # started in the middle of a print: the state is only reported when it changes
            if not (state in RUNNING or (state is None and self._between())) or now - self.changed > 300:
                return None
            percent, minutes = s.get("mc_percent"), s.get("mc_remaining_time")
            return Druck(s.get("subtask_name") or "Print", "druckt", 0, percent / 100 if percent is not None else None,
                         minutes * 60 if minutes else None)
