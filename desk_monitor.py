"""Desk Monitor: shows on an ESP32 with an OLED what Claude Code is doing, otherwise the time.

Only reads (session list and transcripts in ~/.claude), draws a 128x64 image from it and
sends it to the ESP32 by USB or Wi-Fi. Unofficial, not affiliated with Anthropic.
"""
import argparse
import ctypes
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from printer import PrinterReader

HIER = Path(__file__).resolve().parent
CLAUDE = Path.home() / ".claude"
CLAUDE_APP = Path(os.environ.get("APPDATA", "")) / "Claude/claude-code-sessions"
STANDARD = {
    "address": "desk-monitor.local",  # or the IP shown on the display
    "usb_port": "auto",                 # "auto", "COM5" or "off"
    "page_seconds": 6,                # switching between several sessions
    "done_minutes": 10,               # DONE stays on for at most this long
    # optional: a Bambu Lab printer in your home network, only read, never controlled
    "printer_ip": "",
    "printer_serial": "",
    "printer_access_code": "",
}
FERTIG_SEKUNDEN = 5  # DONE stays on at least this long, even if the chat is already open
BILD_SEKUNDEN = 1  # redraw interval; only changes are sent
# USB chips found on ESP32 boards. Other COM devices are never touched.
ESP_CHIPS = {0x10C4, 0x1A86, 0x303A, 0x0403}
log = logging.getLogger("monitor")


# ---------------------------------------------------------------- read Claude Code

@dataclass
class Verlauf:
    """Follows a transcript and keeps the plan and the last action."""
    pfad: Path
    stelle: int = 0
    plan: list = field(default_factory=list)  # [text, status]
    aktion: str = ""
    offene_frage: str | None = None
    gesehen: set = field(default_factory=set)

    def lesen(self):
        try:
            groesse = self.pfad.stat().st_size
            if groesse < self.stelle:
                self.__init__(self.pfad)
            if groesse == self.stelle:
                return
            with self.pfad.open("rb") as f:
                f.seek(self.stelle)
                for zeile in f:
                    if not zeile.endswith(b"\n"):
                        break  # still being written
                    self.stelle += len(zeile)
                    if b'"tool_use"' in zeile or b'"tool_result"' in zeile:
                        self._zeile(zeile)
        except OSError as e:
            log.debug("Transcript not readable: %s", e)

    def _zeile(self, zeile):
        try:
            j = json.loads(zeile)
        except ValueError:
            return
        if j.get("type") not in ("assistant", "user") or j.get("isSidechain"):
            return
        inhalt = (j.get("message") or {}).get("content")
        for b in inhalt if isinstance(inhalt, list) else []:
            if b.get("type") == "tool_result" and b.get("tool_use_id") == self.offene_frage:
                self.offene_frage = None
            elif b.get("type") == "tool_use" and b.get("id") not in self.gesehen:
                self.gesehen.add(b.get("id"))
                self._werkzeug(b.get("name", ""), b.get("input") or {}, b.get("id"))

    def _werkzeug(self, name, ein, id_):
        kurz = name.rsplit("__", 1)[-1]
        if kurz == "update_plan":
            self._plan(ein)
        elif kurz == "TodoWrite":
            self.plan = [[t.get("activeForm") or t.get("content", ""), t.get("status")] for t in ein.get("todos", [])]
        elif kurz == "wrap_up":
            for p in self.plan:
                p[1] = "completed"
        else:
            if kurz in ("AskUserQuestion", "ExitPlanMode"):
                self.offene_frage = id_
            self.aktion = aktion_text(kurz, ein)

    def _plan(self, ein):
        if isinstance(ein.get("items"), list):
            self.plan = [[i.get("content", ""), i.get("status")] for i in ein["items"] if isinstance(i, dict)]
        if ein.get("advance"):
            offen = [p for p in self.plan if p[1] == "in_progress"]
            for p in offen:
                p[1] = "completed"
            naechster = next((p for p in self.plan if p[1] == "pending"), None)
            if naechster:
                naechster[1] = "in_progress"
        for n in ein.get("done") or []:
            if 0 < n <= len(self.plan):
                self.plan[int(n) - 1][1] = "completed"
        start = ein.get("start")
        if start and 0 < start <= len(self.plan):
            self.plan[int(start) - 1][1] = "in_progress"


def aktion_text(name, ein):
    datei = Path(str(ein.get("file_path", ""))).name
    if name in ("Edit", "Write", "NotebookEdit"):
        return f"Writing {datei}"
    if name == "Read":
        return f"Reading {datei}"
    return {
        "Bash": "Running command", "PowerShell": "Running command",
        "Grep": "Searching files", "Glob": "Searching files",
        "WebSearch": "Searching the web", "WebFetch": "Reading web page",
        "Agent": "Agent at work", "Task": "Agent at work",
        "AskUserQuestion": "Has a question", "ExitPlanMode": "Approve the plan?",
    }.get(name, "Using a tool")


@dataclass
class Sitzung:
    id: str
    name: str
    zustand: str  # working, waiting, done, idle
    seit: float   # seconds
    plan: list
    aktion: str


def prozess_lebt(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, int(pid))  # query status only
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return code.value == 259


def claude_vorn():
    """Is a window of the Claude app in the foreground?"""
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetForegroundWindow.restype = k.OpenProcess.restype = ctypes.c_void_p
    pid = ctypes.c_ulong()
    u.GetWindowThreadProcessId(ctypes.c_void_p(u.GetForegroundWindow()), ctypes.byref(pid))
    h = k.OpenProcess(0x1000, False, pid.value)
    if not h:
        return False
    name, laenge = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    k.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, name, ctypes.byref(laenge))
    k.CloseHandle(ctypes.c_void_p(h))
    return name.value.lower().endswith("\\claude.exe")


class Gelesen:
    """Knows from the Claude app's files when a chat was last opened."""

    def __init__(self, ordner=CLAUDE_APP, vorn=claude_vorn):
        self.ordner, self.vorn, self.dateien = Path(ordner), vorn, {}

    def aktualisieren(self):
        for f in self.ordner.glob("*/*/local_*.json"):
            try:
                stand = f.stat().st_mtime_ns
                if self.dateien.get(f, (0,))[0] != stand:
                    d = json.loads(f.read_text(encoding="utf-8"))
                    self.dateien[f] = stand, d.get("cliSessionId"), (d.get("lastFocusedAt") or 0) / 1000
            except (OSError, ValueError):
                continue  # being written, try again next time

    def gesehen(self, sid, fertig_um):
        chats = {}
        for _, chat, offen in self.dateien.values():
            chats[chat] = max(offen, chats.get(chat, 0))
        if sid not in chats:
            return False
        # opened after it finished, or it is the open chat and the app is in front
        return chats[sid] >= fertig_um or (chats[sid] == max(chats.values()) and self.vorn())


class ClaudeLeser:
    def __init__(self, wurzel=CLAUDE, fertig_minuten=10, lebt=prozess_lebt, gelesen=None):
        self.wurzel, self.fertig, self.lebt = Path(wurzel), fertig_minuten * 60, lebt
        self.gelesen = gelesen or Gelesen()
        self.gesehen = {}  # session -> finish time you have already seen
        self.verlaeufe = {}

    def sitzungen(self, jetzt=None):
        jetzt = jetzt or time.time()
        aus = []
        self.gelesen.aktualisieren()
        for f in (self.wurzel / "sessions").glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                sid = d["sessionId"]
                if not self.lebt(d["pid"]):
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            v = self._verlauf(sid)
            status = d.get("status")
            stand = (d.get("statusUpdatedAt") or d.get("updatedAt") or 0) / 1000
            plan, aktion = [], ""
            if v:
                v.lesen()
                plan, aktion = v.plan, v.aktion
            if status == "waiting" or (v and v.offene_frage and status != "idle"):
                zustand, seit = "wartet", jetzt - stand
            elif status == "busy":
                zustand = "arbeitet"
                seit = jetzt - (d.get("promptedAt") or d.get("statusUpdatedAt") or jetzt * 1000) / 1000
                if plan and all(p[1] == "completed" for p in plan):
                    plan = []  # belongs to the previous task
            else:
                seit = jetzt - stand
                zustand = "fertig" if d.get("promptedAt") and seit < self.fertig else "ruht"
                if zustand == "fertig" and seit >= FERTIG_SEKUNDEN:
                    if self.gesehen.get(sid) == stand or self.gelesen.gesehen(sid, stand):
                        self.gesehen[sid] = stand  # stays seen, even if you switch away
                        zustand = "ruht"
            aus.append(Sitzung(sid, d.get("name") or "Claude", zustand, max(0, seit), plan, aktion))
        rang = {"wartet": 0, "arbeitet": 1, "fertig": 2, "ruht": 3}
        return sorted(aus, key=lambda s: (rang[s.zustand], s.id))

    def _verlauf(self, sid):
        if sid not in self.verlaeufe:
            pfad = next((self.wurzel / "projects").glob(f"*/{sid}.jsonl"), None)
            if not pfad:
                return None
            self.verlaeufe[sid] = Verlauf(pfad)
        return self.verlaeufe[sid]


# ---------------------------------------------------------------- draw

def schrift(datei, groesse):
    try:
        return ImageFont.truetype(f"C:/Windows/Fonts/{datei}", groesse)
    except OSError:
        return ImageFont.load_default(groesse)


KLEIN, FETT, MITTE, GROSS = (schrift("tahoma.ttf", 11), schrift("tahomabd.ttf", 11),
                             schrift("tahomabd.ttf", 20), schrift("tahomabd.ttf", 26))


def dauer(s):
    m = int(s) // 60
    return f"{m // 60}:{m % 60:02} h" if m >= 60 else f"{m} min"


FUELLWOERTER = set("mit und für von zu der die das den dem ein eine in im auf am an & - + with and for from to the a of on".split())


def kurz(t, font, breite):
    """Shortens at a word boundary."""
    if font.getlength(t) <= breite:
        return t
    worte = t.split()
    while len(worte) > 1:
        worte.pop()
        while len(worte) > 1 and worte[-1].lower() in FUELLWOERTER:
            worte.pop()
        if font.getlength(" ".join(worte)) <= breite:
            return " ".join(worte)
    t = worte[0] if worte else ""
    while t and font.getlength(t + "...") > breite:
        t = t[:-1]
    return t + "..."


def funke(d, x, y, takt, aktiv):
    """Small spinner."""
    strahlen = [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]
    for i, (dx, dy) in enumerate(strahlen):
        lang = 5 if not dx or not dy else 3
        if aktiv and (i - takt) % 8 in (1, 2, 3):
            lang -= 2
        d.line((x + dx * 2, y + dy * 2, x + dx * lang, y + dy * lang), fill=1)


def drucker_symbol(d, x, y, takt, aktiv):
    d.rectangle((x, y, x + 10, y + 10), outline=1)
    duese = x + 2 + (takt % 5 if aktiv else 2)
    d.rectangle((duese, y + 2, duese + 2, y + 4), fill=1)
    d.line((x + 2, y + 8, x + 8, y + 8), fill=1)


def seite(d, symbol, titel, gross, neben, unten, anteil, uhr, nr, anzahl):
    """Common layout: title and time on top, big state, one line and a bar below.
    The top 16 rows match the yellow stripe of two-color OLEDs."""
    symbol(d)
    d.text((16, 0), titel, font=FETT, fill=1)
    d.text((128 - FETT.getlength(uhr), 0), uhr, font=FETT, fill=1)
    for i in range(anzahl if anzahl > 1 else 0):
        x = 78 - anzahl * 5 // 2 + i * 5
        d.rectangle((x, 6, x + 1, 7), fill=1) if i != nr else d.rectangle((x - 1, 5, x + 2, 8), fill=1)
    d.text((0, 16), gross, font=MITTE, fill=1)
    d.text((128 - KLEIN.getlength(neben), 24), neben, font=KLEIN, fill=1)
    d.text((0, 42), kurz(unten, KLEIN, 128), font=KLEIN, fill=1)
    if anteil is not None:
        d.line((0, 61, 127, 61), fill=1)
        d.rectangle((0, 60, round(127 * anteil), 62), fill=1)


def zeichne(sitzungen, takt, seite_takte=24, jetzt=None, druck=None):
    im = Image.new("1", (128, 64))
    d = ImageDraw.Draw(im)
    d.fontmode = "1"
    jetzt = jetzt or datetime.now()
    aktiv = [s for s in sitzungen if s.zustand != "ruht"]
    seiten = aktiv + ([druck] if druck else [])
    if not seiten:
        # the clock moves to avoid burn-in
        x = 2 + jetzt.minute * 7 % 40
        y = 2 + jetzt.minute * 5 % 18
        d.text((x, y), f"{jetzt:%H:%M}", font=GROSS, fill=1)
        tag = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[jetzt.weekday()]
        d.text((x + 2, y + 31), f"{tag}, {jetzt:%Y-%m-%d}", font=KLEIN, fill=1)
        return im
    nr = takt // seite_takte % len(seiten)
    uhr = f"{jetzt:%H:%M}"
    if nr == len(aktiv):
        p = druck
        laeuft = p.zustand == "druckt"
        gross = {"fertig": "Done", "fehler": "Failed"}.get(
            p.zustand, "Printing" if p.anteil is None else f"{int(p.anteil * 100)} %")
        neben = "" if not laeuft or p.rest is None else f"{dauer(p.rest)} left" if p.rest >= 60 else "almost done"
        seite(d, lambda d: drucker_symbol(d, 0, 1, takt, laeuft), "Printer", gross, neben, p.name, p.anteil,
              uhr, nr, len(seiten))
        return im
    s = aktiv[nr]
    fertig = sum(p[1] == "completed" for p in s.plan)
    laeuft = s.zustand == "arbeitet"
    if s.plan:
        anteil = fertig / len(s.plan)
    else:
        anteil = 1 if s.zustand == "fertig" else None  # no plan: progress is unknown

    def symbol(d):
        if laeuft:
            funke(d, 5, 6, takt, True)
        elif s.zustand == "fertig":
            d.line((1, 6, 4, 9, 10, 3), fill=1, width=2)
        elif takt % 2 == 0:  # blinks when you are needed
            d.rectangle((4, 1, 6, 7), fill=1)
            d.rectangle((4, 10, 6, 11), fill=1)
    seite(d, symbol, "Claude", {"arbeitet": "Working", "wartet": "Waiting", "fertig": "Done"}[s.zustand],
          f"{fertig}/{len(s.plan)}" if s.plan and laeuft else "", s.name, anteil, uhr, nr, len(seiten))
    return im


def zu_bytes(im):
    """SSD1306 format: 8 pages of 128 columns, bit 0 on top."""
    p = im.load()
    return bytes(sum(1 << b for b in range(8) if p[x, s * 8 + b]) for s in range(8) for x in range(128))


# ---------------------------------------------------------------- send

class Usb:
    name = "USB"

    def __init__(self, port):
        self.port, self.ser = port, None

    def _oeffnen(self):
        import serial
        from serial.tools import list_ports
        ports = [self.port] if self.port != "auto" else [p.device for p in list_ports.comports() if p.vid in ESP_CHIPS]
        for port in ports:
            s = serial.Serial(baudrate=115200, timeout=1, write_timeout=1)
            s.port, s.dtr, s.rts = port, False, False  # otherwise the board resets
            try:
                s.open()
            except serial.SerialException:
                continue  # e.g. used by the Arduino serial monitor
            self.ser = s
            return True
        return False

    def senden(self, daten):
        if not self.ser and not self._oeffnen():
            return False
        try:
            self.ser.reset_input_buffer()
            self.ser.write(b"CMF1" + daten + (sum(daten) & 0xFFFF).to_bytes(2, "little"))
            ende = time.monotonic() + 1
            while time.monotonic() < ende:
                if b"CM-OK" in self.ser.readline():
                    return True
        except OSError:  # includes SerialException
            pass
        try:
            self.ser.close()
        finally:
            self.ser = None
        return False


class Wlan:
    name = "Wi-Fi"

    def __init__(self, adresse):
        self.adresse, self.ip = adresse, None

    def senden(self, daten):
        try:
            if not self.ip:
                host, _, port = self.adresse.partition(":")
                self.ip = socket.gethostbyname(host) + (f":{port}" if port else "")
            r = urllib.request.Request(f"http://{self.ip}/frame", daten, {"Content-Type": "application/octet-stream"})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=2) as a:
                return a.read(16) == b"CM-OK"
        except (OSError, urllib.error.URLError, ValueError):
            self.ip = None
            return False


def laufen(cfg):
    leser = ClaudeLeser(fertig_minuten=cfg["done_minutes"])
    drucker = PrinterReader(cfg["printer_ip"], cfg["printer_serial"], cfg["printer_access_code"], cfg["done_minutes"]) \
        if cfg["printer_ip"] and cfg["printer_serial"] and cfg["printer_access_code"] else None
    if drucker:
        drucker.start()
    wege = [Usb(cfg["usb_port"])] if cfg["usb_port"] != "off" else []
    wege.append(Wlan(cfg["address"]))
    weg, naechster_versuch, zuletzt, gesendet = None, 0, None, 0
    takt = 0
    log.info("Started, looking for the display ...")
    fehler = ""
    while True:
        beginn = time.monotonic()
        try:
            daten = zu_bytes(zeichne(leser.sitzungen(), takt, max(1, int(cfg["page_seconds"] / BILD_SEKUNDEN)),
                                     druck=drucker.druck() if drucker else None))
            if weg and (daten != zuletzt or beginn - gesendet > 5):
                if weg.senden(daten):
                    zuletzt, gesendet = daten, beginn
                else:
                    log.info("Lost connection by %s, searching again ...", weg.name)
                    weg = None
            elif not weg and beginn >= naechster_versuch:
                weg = next((w for w in wege if w.senden(daten)), None)
                if weg:
                    log.info("Display found by %s", weg.name)
                naechster_versuch = beginn + 5
        except Exception as e:  # runs unattended: log and go on
            if repr(e) != fehler:
                fehler = repr(e)
                log.exception("Error, continuing")
        takt += 1
        time.sleep(max(0.02, BILD_SEKUNDEN - (time.monotonic() - beginn)))


def einstellungen():
    datei = HIER / "config.json"
    if not datei.exists():
        datei.write_text(json.dumps(STANDARD, indent=2, ensure_ascii=False), encoding="utf-8")
    return STANDARD | json.loads(datei.read_text(encoding="utf-8-sig"))


def main():
    a = argparse.ArgumentParser(description="Claude Code status on an ESP32 display")
    a.add_argument("--image", metavar="PNG", help="save the current image enlarged, send nothing")
    a.add_argument("--status", action="store_true", help="list detected sessions, send nothing")
    args = a.parse_args()
    datei = RotatingFileHandler(HIER / "desk_monitor.log", maxBytes=200_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=[datei, logging.StreamHandler()])
    cfg = einstellungen()
    if args.image or args.status:
        s = ClaudeLeser(fertig_minuten=cfg["done_minutes"]).sitzungen()
        if args.status:
            for x in s:
                print(f"{dict(arbeitet='working', wartet='waiting', fertig='done', ruht='idle')[x.zustand]:9} {dauer(x.seit):>7}  {sum(p[1] == 'completed' for p in x.plan)}/{len(x.plan)}  {x.name}  [{x.aktion}]")
        if args.image:
            zeichne(s, 0).resize((768, 384)).save(args.image)
        return
    # only one instance
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW(None, False, "Desk-Monitor")
    if ctypes.get_last_error() == 183:
        log.info("Already running.")
        return
    try:
        laufen(cfg)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
