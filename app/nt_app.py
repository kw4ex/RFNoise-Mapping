#!/usr/bin/env python3
"""
nt_app.py - the RFI Trail control panel.

Double-click the "RFI Trail" icon and this program starts a small web page on your own
computer and opens it in your browser. Every button on that page ends up in a function here.

HOW THE PROGRAM FLOWS
  main()  -> find a free port, start the little web server, open the browser
  Browser -> asks the server for information (/api/state, /api/live) and sends button
             presses (/api/start, /api/stop, /api/map, /api/email ...)
  Start   -> launches nt_logger.py as a separate program that writes the CSV
  Make map-> calls make_map.build_map() and shows the finished HTML map

Your data lives next to the program (Windows install: C:\\RadioScripts\\RFI_Trail) or, on a Mac,
in the "RFI Trail" folder in your home folder (Mac) - in the folders {Drives, Maps, Exports, Backups, Settings}
"""
import argparse
import base64
import csv
import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import nt_common as C
import nt_log as L
import check_setup
import gps_detect
import device_guard
import make_map
import numpy as np
from panadapter import PAN, PANS, pan_for, pan_all, pan_stop_all, pan_running, REC, REC_RATE, REC_HEADER
from slices import SLICES
import hl2
import radio_plugins
RTL_IDS = C.RTL_IDS

DEFAULT_PORT = 8790
LOGGER_PORT = 8775
HERE = C.app_dir()
from panadapter import AUDIO_RATE as C_AUDIO_RATE

DEFAULT_CONFIG = {
    "route_name": "",
    "practice": False,
    "gps_mode": "iphone",            # iphone | usb
    "gps_host": "172.20.10.1",       # the iPhone's usual address on its own Personal Hotspot
    "gps_port": 11123,               # GPS2IP's usual port
    "email_method": "auto",           # how the Email button works: auto (Mail / Outlook, file attached) | default (the computer's email program, blank email) | gmail (Gmail in the browser)
    "gps_proto": "tcp",              # tcp: the program connects to the phone | udp: the phone sends to this computer
    "gps_serial": "",
    "gps_baud": 9600,
    "auto_map": True,
    "spacing_ft": 10,
    "sample_mode": "distance",
    "interval_s": 5,
    "auto_pause": False,             # pause by itself when the vehicle has stopped moving
    "auto_pause_s": 10,              # ... for this many seconds
    "if_gain_db": 40,
    "rf_gain_state": 0,
    "use_sdrplay": True,             # the radios you have; each frequency slot picks one of them
    "use_hl2": False,
    "use_anan": False,               # ANAN radio (OpenHPSDR Protocol 2)
    "use_rtl": False,                # RTL-SDR dongles (up to 4, untested on real dongles in 1.4.0)
    "use_cat": False,                # radios read over a USB / serial CAT cable (Icom, Yaesu, Kenwood, Elecraft)
    "cat_radios": [],                # each: {"model","port","baud","civ_addr","mode": "follow"|"control"}; slot values cat1..cat4
    "radio_cal": {},                 # 3.0.0b: calibration (dB) per RADIO, e.g. {"rtl1": 4.5, "sdrplay": -2}: it follows the radio from slot to slot
    "rtl_gain_db": {},               # tuner gain per dongle, 0 to 49 dB, e.g. {"rtl1": 30}
    "hl2_ip": "",                    # empty = search the network
    "hw_profiles": [],               # saved hardware setups (name + radios + GPS + slots), 0.9.0
    "anan_ip": "",                   # ANAN radio: empty = search the network (used for slots)
    "browser": "chrome",             # chrome = open the program in Google Chrome (if it is installed) | default = your normal browser
    "hl2_speed": "normal",           # how often the Hermes slot pictures refresh: smooth | normal | light
    "hl2_rate": 96000,               # samples per second per receiver: 48000, 96000, 192000 or 384000
    "hl2_gain_db": 15,               # Hermes Lite 2 low-noise-amplifier gain, -12 to +48
    "channels": [
        {"mhz": 3.700, "bw_khz": 5.0, "cal_db": 0.0, "radio": "auto"},
        {"mhz": 7.300, "bw_khz": 5.0, "cal_db": 0.0, "radio": "auto"},
        {"mhz": 148.000, "bw_khz": 10.0, "cal_db": 0.0, "radio": "auto"},
        {"mhz": "", "bw_khz": 5.0, "cal_db": 0.0, "radio": "auto"},
    ],
    "perf": {},                      # result of the last "Max speed test" (reading-round time, max safe speed)
    "sdr_live": -1,                  # which SDRplay slot is the live one (-1 = the lowest-numbered SDRplay slot)
    "pan_mem": None,                 # saved panadapter memory frequencies (None = show the starter list)
    "phone_access": True,            # 2.0.0d: a phone/tablet (iPhone, iPad, Android) may open this window too, with the secret link/QR code
    "quit_when_closed": True,        # 2.0.0c: close the program by itself when the browser window is closed
    "token": "",
}


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------
def python_exe():
    """The Python to launch helpers with (on Windows the window-less pythonw.exe is swapped for python.exe)."""
    exe = sys.executable
    if C.IS_WIN and exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(alt):
            return alt
    return exe


def free_port(start):
    import socket
    for p in range(start, start + 50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return start


def safe_name(name, folder, exts):
    """Accept only a plain file name that really exists in `folder`."""
    name = os.path.basename(name or "")
    path = os.path.join(folder, name)
    if not name or not name.lower().endswith(exts) or not os.path.isfile(path):
        raise ValueError("File not found: " + name)
    return path


def open_url(url):
    """Open the control panel in Google Chrome when the settings say so (Safari holds sound back), else the normal browser."""
    try:
        if (APP.cfg.get("browser") or "chrome") == "chrome":
            if C.IS_MAC:
                if subprocess.run(["open", "-a", "Google Chrome", url], capture_output=True).returncode == 0:
                    return
            elif C.IS_WIN:
                for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
                    if base:
                        exe = os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
                        if os.path.isfile(exe):
                            subprocess.Popen([exe, url])
                            return
    except Exception:
        pass
    webbrowser.open(url)


def open_path(path, reveal=False):
    """Open a folder/file with the computer's normal program (or show it in Finder/Explorer).
    3.0.0v: returns True/False as before, and remembers WHY it failed in OPEN_ERR so the screen can say so."""
    global OPEN_ERR
    OPEN_ERR = ""
    try:
        if C.IS_MAC:
            tries = [["open", "-R", path]] if reveal else [["open", path]]
            if reveal:      # if that does not work: ask Finder itself, then just open the folder
                esc = path.replace("\\", "\\\\").replace('"', '\\"')
                tries.append(["osascript", "-e", 'tell application "Finder" to reveal POSIX file "%s"' % esc, "-e", 'tell application "Finder" to activate'])
                tries.append(["open", os.path.dirname(path)])
            for cmd in tries:
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
                except Exception as e:
                    OPEN_ERR = "%s: %s" % (cmd[0], e)
                    continue
                if r.returncode == 0:
                    return True
                OPEN_ERR = ("%s said: %s" % (cmd[0], (r.stderr or r.stdout or "code %s" % r.returncode).strip()))[:300]
                L.warn("could not show %s with %s: %s" % (path, cmd[0], OPEN_ERR))
            return False
        elif C.IS_WIN:
            if reveal:
                subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])
            else:
                os.startfile(path)  # noqa
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) if reveal else path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception as e:
        OPEN_ERR = str(e)[:300]
        return False


OPEN_ERR = ""


def dist_m(a, b):
    kx = 111320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((b[1] - a[1]) * kx, (b[0] - a[0]) * 111320.0)


# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# 2.0.0c: close the program by itself when the browser window is closed.
# Every open panel page announces itself with each request (X-NT-Client) and says goodbye when it is closed.
CLIENTS = {}                       # page id -> time it was last heard from
_CL = {"lock": threading.Lock(), "seen": False, "gone_at": 0.0}
QC_GRACE = float(os.environ.get("NT_QC_GRACE", "20"))     # seconds after the last page said goodbye (a reload comes back sooner)
QC_STALE = float(os.environ.get("NT_QC_STALE", "240"))    # a page not heard from for this long is treated as gone (frozen tab, crash)
QC_PHONE = float(os.environ.get("NT_QC_PHONE", "1800"))   # a phone page may sleep longer (screen locked) before it counts as gone
QC_NOPAGE = float(os.environ.get("NT_QC_NOPAGE", "300"))  # no page ever opened within this time after start-up


def note_client(cid):
    cid = (cid or "")[:64]
    if not cid:
        return
    with _CL["lock"]:
        CLIENTS[cid] = time.time()
        _CL["seen"] = True


def drop_client(cid):
    with _CL["lock"]:
        if CLIENTS.pop((cid or "")[:64], None) is not None and not CLIENTS:
            _CL["gone_at"] = time.time()


def quit_when_closed_due(now, started, busy):
    """True when the program should close itself because its browser window is gone."""
    if busy:
        return False
    with _CL["lock"]:
        for k, v in list(CLIENTS.items()):
            if now - v > (QC_PHONE if k.startswith("ph-") else QC_STALE):
                del CLIENTS[k]
                if not CLIENTS:
                    _CL["gone_at"] = now - QC_GRACE      # a silent page is already past its grace time
        if CLIENTS:
            return False
        if not _CL["seen"]:
            return now - started > QC_NOPAGE
        return now - _CL["gone_at"] >= QC_GRACE


def shutdown_program(reason):
    L.info(reason)
    try:
        pan_stop_all(); SLICES.stop(); APP.stop()
    except Exception:
        pass
    kill_stray_copies()
    os._exit(0)


def watch_browser():
    started = time.time()
    while True:
        time.sleep(3)
        try:
            if not APP.cfg.get("quit_when_closed", True):
                continue
            busy = APP.running() or REC.active()          # never while a drive or an audio recording is going
            if quit_when_closed_due(time.time(), started, busy):
                shutdown_program("the browser window was closed, so the program closed itself")
        except Exception:
            pass


def kill_stray_copies():
    """Stop any OTHER copy of this program (or its logger) still running, so none is left holding a radio.
    Skips this process. Mac and Linux only; on Windows the quit button alone is used."""
    if sys.platform == "win32":
        return
    try:
        me = os.getpid()
        for pat in ("nt_app.py", "nt_logger.py"):
            r = subprocess.run(["pgrep", "-f", pat], capture_output=True, text=True, timeout=3)
            for tok in r.stdout.split():
                pid = int(tok)
                if pid == me:
                    continue
                try:
                    cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout
                except Exception:
                    cmd = ""
                if " -c " in cmd:                            # the little launcher that starts a restart: leave it alone
                    continue
                try:
                    os.kill(pid, 15)
                except Exception:
                    pass
    except Exception:
        pass


def close_browser_tabs(port):
    """After Quit: ask the Mac's browser to close the RFI Trail tab(s) so no dead window is left behind.
    Only browsers that are already running are asked (never started), and any failure is ignored."""
    if not C.IS_MAC:
        return
    import subprocess
    for app in ("Safari", "Google Chrome", "Microsoft Edge", "Brave Browser", "Arc", "Chromium"):
        try:
            if subprocess.run(["pgrep", "-x", app], capture_output=True, timeout=2).returncode != 0:
                continue
            for host in ("localhost", "127.0.0.1"):
                url = "http://%s:%d" % (host, port)
                script = ('tell application "%s"\nrepeat with w in (every window)\ntry\n'
                          'close (every tab of w whose URL starts with "%s")\nend try\nend repeat\nend tell') % (app, url)
                subprocess.run(["osascript", "-e", script], capture_output=True, timeout=4)
        except Exception:
            pass


# The application state (one instance)
# ----------------------------------------------------------------------------
MUTE_ALL = [False]      # master mute for sound in every browser tab

class App:
    def __init__(self):
        self.data = C.data_dir()
        self.drives_dir = C.sub_dir("Drives")
        self.maps_dir = C.sub_dir("Maps")
        self.exports_dir = C.sub_dir("Exports")
        self.backups_dir = C.sub_dir("Backups")
        self.rec_dir = C.sub_dir("Recordings")
        self.settings_dir = C.sub_dir("Settings")
        self.cfg_path = os.path.join(self.settings_dir, "config.json")
        self.cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        raw = {}
        if os.path.exists(self.cfg_path):
            try:
                with open(self.cfg_path) as f:
                    raw = json.load(f)
                self.cfg.update(raw)
            except Exception:
                pass
        # Earlier versions had ONE radio picker ("radio": sdrplay|hl2). Carry that choice over once.
        old = self.cfg.pop("radio", None)
        if old is not None and "use_hl2" not in raw:
            self.cfg["use_hl2"] = (old == "hl2")
            self.cfg["use_sdrplay"] = (old != "hl2")
        if not self.cfg.get("phone_default_2_0_0d"):          # 2.0.0d: phone/tablet access became the normal setting; carry it over once
            self.cfg["phone_access"] = True
            self.cfg["phone_default_2_0_0d"] = True
            try:
                with open(self.cfg_path, "w") as f:
                    json.dump(self.cfg, f, indent=2)
            except Exception:
                pass
        for ch in self.cfg.get("channels", []):
            ch.setdefault("radio", "auto")
        os.environ["NT_ANAN_IP"] = str(self.cfg.get("anan_ip", "") or "")
        if not self.cfg.get("token"):
            self.cfg["token"] = secrets.token_urlsafe(12)
        self.save_cfg()
        self.lock = threading.Lock()
        self.slot_warn = {}                    # live view: slot number -> why that one slot could not be used (the other slots still run)
        self.starting = False                  # True while the logger is being started: nothing else may open the radios then
        self.proc = None
        self.logger_port = LOGGER_PORT
        self.logger_log = os.path.join(self.settings_dir, "logger.log")
        self.active_csv = None
        self._cache = {}
        self.hw_cache = {}                     # what the last hardware scan found, per radio type
        self.port = DEFAULT_PORT
        self.server = None

    # ---- config
    def save_cfg(self):
        with open(self.cfg_path, "w") as f:
            json.dump(self.cfg, f, indent=2)

    def recordings(self):
        out = []
        for fn in sorted(os.listdir(self.rec_dir), reverse=True):
            if not fn.lower().endswith(".wav"):
                continue
            p = os.path.join(self.rec_dir, fn)
            try:
                size = os.path.getsize(p)
                out.append({"file": fn, "size_kb": round(size / 1024),
                            "seconds": round(max(0, size - REC_HEADER) / float(REC_RATE), 1),
                            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(p)))})
            except OSError:
                pass
        return out

    def update_cfg(self, new):
        allowed = set(DEFAULT_CONFIG) - {"token"}
        with self.lock:
            for k, v in new.items():
                if k in allowed:
                    self.cfg[k] = v
            self.save_cfg()
        os.environ["NT_ANAN_IP"] = str(self.cfg.get("anan_ip", "") or "")     # the logger and the live view read it

    def sync_slices(self, raw_channels):
        """Make the slices preview (the Hermes, ANAN and CAT radios) run with these slots: start it, or follow the slots, or restart it for a radio it never opened."""
        c = self.cfg
        chans = self.clean_channels(raw_channels, for_slices=True)
        gain = {"if_gain_db": int(c["if_gain_db"]), "rf_gain_state": int(c["rf_gain_state"]),
                "hl2_gain_db": int(c.get("hl2_gain_db", 15)), "view_speed": c.get("hl2_speed", "normal"),
                "rtl_gain_db": dict(c.get("rtl_gain_db") or {}), "cat_radios": list(c.get("cat_radios") or [])}
        if not SLICES.running:
            SLICES.start(bool(c.get("practice")), chans, c.get("hl2_ip", ""), int(c.get("hl2_rate", 96000)), gain)
            return "started"
        opened = getattr(getattr(SLICES, "sdr", None), "radios", None)
        failed = getattr(getattr(SLICES, "sdr", None), "failed", None) or {}
        if opened is not None and not c.get("practice"):
            for ch in chans:
                if ch["radio"] not in opened and ch["radio"] not in failed and not ch.get("skip"):
                    SLICES.start(False, chans, c.get("hl2_ip", ""), int(c.get("hl2_rate", 96000)), gain)
                    return "restarted"
        SLICES.set(channels=chans)
        return "following"

    # ---- logger process control
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def gps_spec(self):
        c = self.cfg
        if c["practice"]:
            return "sim"
        if c["gps_mode"] == "usb":
            if not c["gps_serial"]:
                raise ValueError("Pick the USB GPS port first (or choose iPhone / Practice mode).")
            return f"serial:{c['gps_serial']}:{int(c['gps_baud'])}"
        if c.get("gps_proto") == "udp":                       # 3.0.0r: the phone's app sends to this computer; no phone address needed
            return f"udp:{int(c['gps_port'])}"
        if not c["gps_host"]:
            raise ValueError("Type the iPhone address (on the hotspot it is usually 172.20.10.1) and the port shown in the GPS app.")
        return f"tcp:{c['gps_host']}:{int(c['gps_port'])}"

    HL2_MAX_MHZ = 38.0
    ANAN_MAX_MHZ = 55.0

    def resolve_radio(self, mhz, want, practice=False):
        """Which radio measures this frequency slot. want = auto | hl2 | sdrplay (the slot's choice)."""
        cat_ids = [d["id"] for d in radio_plugins.get("cat").entries(self.cfg)]
        if practice:
            return want if want in ("hl2", "anan", "sdrplay") + RTL_IDS + tuple(cat_ids) else "sdrplay"      # practice mode simulates everything anyway
        use_s = bool(self.cfg.get("use_sdrplay", True))
        use_h = bool(self.cfg.get("use_hl2", False))
        use_r = bool(self.cfg.get("use_rtl", False))
        use_a = bool(self.cfg.get("use_anan", False))
        use_c = bool(self.cfg.get("use_cat", False))
        if not use_s and not use_h and not use_r and not use_a and not use_c:
            raise ValueError("Tick at least one radio in 'Your radios' (or tick Practice mode).")
        if str(want).startswith("cat") and str(want)[3:].isdigit():                  # a radio on a CAT cable
            if want not in cat_ids:
                raise ValueError(f"The {mhz:g} MHz slot is set to {want}, but no such CAT radio is set up. "
                                 "Add it in Hardware setup (Radios on a CAT cable), or set the slot's Radio to Auto.")
            if not use_c:
                raise ValueError(f"The {mhz:g} MHz slot is set to a CAT radio, but 'Radios on a CAT cable' is not "
                                 "ticked in 'Your radios'. Tick it, or set the slot's Radio to Auto.")
            return want
        w = want if want in ("hl2", "anan", "sdrplay") + RTL_IDS else "auto"
        if w in RTL_IDS:
            if not use_r:
                raise ValueError(f"The {mhz:g} MHz slot is set to RTL-SDR {w[-1]}, but RTL-SDR dongles are not "
                                 "ticked in 'Your radios'. Tick them, or set the slot's Radio to Auto.")
            return w
        if w == "anan":
            if not use_a:
                raise ValueError(f"The {mhz:g} MHz slot is set to the ANAN, but that radio is not "
                                 "ticked in 'Your radios'. Tick it, or set the slot's Radio to Auto.")
            if mhz > self.ANAN_MAX_MHZ:
                raise ValueError(f"{mhz:g} MHz is above what the ANAN can receive (about {self.ANAN_MAX_MHZ:g} MHz). "
                                 "Set that slot's Radio to SDRplay or Auto.")
            return "anan"
        if w == "hl2":
            if not use_h:
                raise ValueError(f"The {mhz:g} MHz slot is set to the Hermes Lite 2, but that radio is not "
                                 "ticked in 'Your radios'. Tick it, or set the slot's Radio to Auto.")
            if mhz > self.HL2_MAX_MHZ:
                raise ValueError(f"{mhz:g} MHz is above what the Hermes Lite 2 can receive (about "
                                 f"{self.HL2_MAX_MHZ:g} MHz). Set that slot's Radio to SDRplay or Auto.")
            return "hl2"
        if w == "sdrplay":
            if not use_s:
                raise ValueError(f"The {mhz:g} MHz slot is set to the SDRplay, but that radio is not "
                                 "ticked in 'Your radios'. Tick it, or set the slot's Radio to Auto.")
            return "sdrplay"
        # Auto: the Hermes Lite 2 takes everything it can hear (its receivers all run at once);
        # the SDRplay takes the rest.
        if use_h and mhz <= self.HL2_MAX_MHZ:
            return "hl2"
        if use_a and mhz <= self.ANAN_MAX_MHZ:
            return "anan"
        if use_s:
            return "sdrplay"
        if use_r:
            return "rtl1"
        raise ValueError(f"{mhz:g} MHz needs the SDRplay radio (the Hermes Lite 2 stops at about "
                         f"{self.HL2_MAX_MHZ:g} MHz), but only the Hermes Lite 2 is ticked in 'Your radios'.")

    def slot_cfg(self):
        c = self.cfg
        return {"channels": c.get("channels", []), "hl2_gain_db": c.get("hl2_gain_db", 15), "radio_cal": c.get("radio_cal", {}), "rtl_gain_db": c.get("rtl_gain_db", {}), "use_rtl": c.get("use_rtl", False),
                "if_gain_db": c.get("if_gain_db", 40), "rf_gain_state": c.get("rf_gain_state", 0),
                "sdr_live": c.get("sdr_live", -1), "hl2_speed": c.get("hl2_speed", "normal")}

    def clean_channels(self, chans, practice=None, for_slices=False):
        """Checks the frequency slots and works out each slot's radio. Returns the list the logger uses."""
        if practice is None:
            practice = bool(self.cfg.get("practice"))
        out = []
        if for_slices:
            self.slot_warn = {}
        first_err = None
        for slot_no, ch in enumerate(chans[:4], 1):
            if str(ch.get("mhz", "")).strip() == "" or str(ch.get("radio")) == "off":
                continue                                   # empty, or switched off with the slot's Radio chooser
            mhz = float(ch["mhz"])
            if not (0.001 <= mhz <= 2000):
                raise ValueError(f"{mhz} MHz is outside the radio's range (0.001 to 2000 MHz).")
            try:
                rad = self.resolve_radio(mhz, str(ch.get("radio") or "auto"), practice)
            except ValueError as e:
                if not for_slices:
                    raise                                  # a drive is never started with a slot quietly left out
                self.slot_warn[slot_no] = str(e)           # live view: only THIS slot says why; the other slots still start
                first_err = first_err or e
                continue
            out.append({"mhz": mhz, "bw_khz": max(0.5, float(ch.get("bw_khz") or 5)),
                        "cal_db": float(ch.get("cal_db") or 0),
                        "mode": (str(ch.get("mode") or "AM").upper() if str(ch.get("mode") or "AM").upper() in ("AM", "SAM", "USB", "LSB", "NFM") else "AM"),
                        "radio": rad,
                        "filt_hz": max(0, int(float(ch.get("filt_hz") or 0))),      # receive filter width the slot asked for (0 = automatic)
                        "pan_follow": bool(ch.get("pan_follow")), "pan_ctr": max(0, int(float(ch.get("pan_ctr") or 0))),
                        "span_khz": min(1600.0, max(0.0, float(ch.get("span_khz") or 0))),      # Flex zoom: panadapter width asked for (0 = default)
                        "slot": slot_no})                  # the slot number on the panel, kept in the drive file
        if for_slices:            # the live-view engine (the panadapter) owns ONE radio (the SDRplay, or an RTL-SDR dongle); the slices preview only serves the others
            for c2 in out:
                if c2["radio"] == "sdrplay" or c2["radio"] in C.RTL_IDS:
                    c2["skip"] = True
        if not out:
            if first_err:
                raise first_err
            raise ValueError("Enter at least one frequency.")
        return out

    def start(self):
        if self.running():
            raise ValueError("Already logging.")
        self.starting = True
        try:
            self._start()
        finally:
            self.starting = False

    def _start(self):
        known = ""
        try:                                               # the live view already found the Hermes: hand its address to the logger
            info = getattr(getattr(SLICES, "sdr", None), "radios", {}).get("hl2")
            info = getattr(info, "info", None)
            if info and info.get("ip"):
                known = "%s,%d" % (info["ip"], int(info.get("nrx", 1)))
        except Exception:
            known = ""
        c = self.cfg
        # 3.0.0d: the SDRplay and the dongles keep their live view running while logging: the logger reads its readings from it.
        # Only the other radios (Hermes, ANAN, CAT...) still need the live view closed first.
        self.panel_radios = set()
        self.slice_radios = set()
        if not c["practice"]:
            _all = {ch["radio"] for ch in self.clean_channels(c["channels"])}
            self.panel_radios = {r for r in _all if r == "sdrplay" or r in C.RTL_IDS}
            self.slice_radios = _all - self.panel_radios            # 3.0.0f: the Hermes, ANAN and CAT radios stay open in the control panel too
        for rid, _p in [("sdrplay", PAN)] + list(PANS.items()):
            if rid not in self.panel_radios:
                _p.stop()
        if self.slice_radios:
            self.sync_slices(c["channels"])                # starts the slices preview if it is not running, or follows the slots
            if not SLICES.running:
                raise ValueError(SLICES.error or "The radio could not be opened.")
        else:
            SLICES.stop()
        GPSMON.release()                                   # the logger needs the GPS port to itself
        c = self.cfg
        spec = self.gps_spec()
        chans = self.clean_channels(c["channels"])
        self.active_radios = sorted({ch["radio"] for ch in chans})
        self.last_chans = chans
        for ch in chans:                                   # make sure each of those radios has its live view running
            rid = ch["radio"]
            if rid in self.panel_radios and not pan_for(rid).running:
                gdb = dict(c.get("rtl_gain_db") or {}).get(rid, 30)
                pan_for(rid).start({"radio": rid, "center": ch["mhz"] * 1e6, "tune": ch["mhz"] * 1e6, "mode": str(ch.get("mode") or "AM"),
                                    "bw": max(ch["bw_khz"] * 1e3, 500.0), "gain_db": gdb, "if_gain": int(c["if_gain_db"]),
                                    "rf_state": int(c["rf_gain_state"]), "auto_gain": False}, False)
        settings_file = os.path.join(self.settings_dir, "logger_settings.json")
        with open(settings_file, "w") as f:
            json.dump({"channels": chans, "spacing_ft": max(2.0, float(c["spacing_ft"])), "paused": False,
                       "sample_mode": "time" if c.get("sample_mode") == "time" else "distance",
                       "interval_s": min(max(0.5, float(c.get("interval_s", 5))), 3600.0),
                       "auto_pause": bool(c.get("auto_pause")), "auto_pause_s": min(max(3.0, float(c.get("auto_pause_s", 10))), 600.0),
                       "if_gain_db": int(c["if_gain_db"]), "rf_gain_state": int(c["rf_gain_state"]),
                       "hl2_gain_db": int(c.get("hl2_gain_db", 15)), "rtl_gain_db": dict(c.get("rtl_gain_db") or {}),
                       "cat_radios": list(c.get("cat_radios") or [])}, f)
        self.logger_port = free_port(LOGGER_PORT)
        cmd = [python_exe(), "-u", os.path.join(HERE, "nt_logger.py"),
               "--gps", spec, "--sdr", "sim" if c["practice"] else "multi",
               "--outdir", self.drives_dir, "--settings", settings_file,
               "--port", str(self.logger_port), "--local-only", "--name", c.get("route_name", "")]
        if c["practice"]:
            cmd += ["--sim-speed", os.environ.get("NT_SIM_SPEED", "20")]
        elif "hl2" in self.active_radios:
            rate = int(c.get("hl2_rate", 96000))
            if known:
                cmd += ["--hl2-known", known]
            cmd += ["--hl2-ip", str(c.get("hl2_ip", "")).strip(),
                    "--hl2-rate", str(rate if rate in (48000, 96000, 192000, 384000) else 96000)]
        log = open(self.logger_log, "w")
        kw = {}
        if C.IS_WIN:
            kw["creationflags"] = 0x08000000        # CREATE_NO_WINDOW
        if self.panel_radios or self.slice_radios:
            kw["env"] = dict(os.environ, NT_PANEL="http://127.0.0.1:%d" % self.port,
                             NT_PANEL_RADIOS=",".join(sorted(self.panel_radios | self.slice_radios)))       # the logger reads those radios from the live views
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=HERE, **kw)
        # wait for it to come up (or die with a message)
        t0 = time.time()
        while time.time() - t0 < 22:
            if self.proc.poll() is not None:
                raise ValueError(self.explain_radio(self.log_tail()) or "The logger stopped right away.")
            st = self.logger_status()
            if st:
                self.active_csv = os.path.basename(st.get("file", ""))
                return
            time.sleep(0.25)
        raise ValueError("The logger did not start in time. " + self.log_tail())

    def logger_raw(self, path, timeout=1.5):
        """GET raw bytes (plus X-Seq/X-Rate) from the logger process."""
        r = urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.logger_port, path), timeout=timeout)
        return r.read(), dict(r.headers)

    def logger_call(self, path, body=None, timeout=1.5):
        url = f"http://127.0.0.1:{self.logger_port}{path}"
        req = urllib.request.Request(url, data=(None if body is None else json.dumps(body).encode()),
                                     method="GET" if body is None else "POST", headers={"X-NT": "1"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def logger_status(self):
        if not self.running():
            return None
        try:
            st = self.logger_call("/status", timeout=0.8)
            if st.get("file"):
                self.active_csv = os.path.basename(st["file"])
            return st
        except Exception:
            return None

    def explain_radio(self, text):
        """When a radio could not be opened, say WHICH slots needed it (and that only assigned radios are ever opened)."""
        text = text or ""
        if "no SDRplay found" not in text:
            return text
        try:
            want = [str(c.get("radio") or "auto") for c in (self.cfg.get("channels") or [])[:4]]
            rows = []
            for c in getattr(self, "last_chans", []) or []:
                if c.get("radio") == "sdrplay":
                    w = want[c["slot"] - 1] if 0 < c.get("slot", 0) <= len(want) else "auto"
                    rows.append("Slot %s (%g MHz)%s" % (c.get("slot"), c.get("mhz"), " is on Auto and only the SDRplay can hear it" if w == "auto" else " is set to the SDRplay"))
            if rows:
                return (text.rstrip() + "\nWhy it was needed: " + "; ".join(rows) + ". "
                        "RFI Trail opens only the radios your slots use. Set that slot's Radio to one that is connected, or to Off.")
        except Exception:
            pass
        return text

    def log_tail(self, n=12):
        try:
            with open(self.logger_log, errors="replace") as f:
                lines = [l.rstrip() for l in f.readlines() if l.strip()]
            return "\n".join(lines[-n:])
        except Exception:
            return ""

    def stop(self):
        csv_name = self.active_csv
        if self.running():
            try:
                self.logger_call("/stop", {}, timeout=2)
            except Exception:
                pass
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        self.proc = None
        self.active_csv = None
        return csv_name

    # ---- hardware: the radio list, slot summary and the "Max speed test" measurement
    RADIO_LABELS = {"hl2": "Hermes Lite 2", "anan": "ANAN", "sdrplay": "SDRplay", "off": "Off"}

    def radio_label(self, rid):
        if rid in self.RADIO_LABELS:
            return self.RADIO_LABELS[rid]
        if str(rid).startswith("rtl"):
            return "RTL-SDR " + str(rid)[3:]
        cat = radio_plugins.get("cat")
        for e in cat.entries(self.cfg):
            if e["id"] == rid:
                return cat.label_for(e)
        return str(rid)

    def slot_summary(self):
        out = []
        for i, ch in enumerate((self.cfg.get("channels") or [])[:4]):
            blank = str(ch.get("mhz", "")).strip() == "" or str(ch.get("radio")) == "off"
            if blank:
                out.append({"slot": i + 1, "on": False})
                continue
            try:
                rid = self.resolve_radio(float(ch["mhz"]), str(ch.get("radio") or "auto"), bool(self.cfg.get("practice")))
                problem = ""
            except ValueError as e:
                rid, problem = str(ch.get("radio") or "auto"), str(e)
            out.append({"slot": i + 1, "on": True, "mhz": float(ch["mhz"]), "radio": rid, "radio_label": self.radio_label(rid),
                        "cal_db": float(ch.get("cal_db") or 0), "mode": str(ch.get("mode") or "AM"), "problem": problem})
        return out

    def hardware_state(self):
        drivers = []
        for d in radio_plugins.DRIVERS:
            row = d.describe()
            row["ticked"] = bool(self.cfg.get(d.cfg_flag)) if d.cfg_flag else False
            row["scan"] = self.hw_cache.get(d.id)
            row["slot_choices"] = [{"value": v, "label": lab} for v, lab in d.slot_values((self.hw_cache.get(d.id) or {}).get("found") or [], self.cfg)] if not d.planned else []
            drivers.append(row)
        return {"drivers": drivers, "slots": self.slot_summary(), "perf": self.cfg.get("perf") or {},
                "practice": bool(self.cfg.get("practice"))}

    def scan_hardware(self):
        """Look for every radio type that can be found. Slow (a few seconds); the page shows a message."""
        if self.running():
            raise ValueError("A drive is being recorded, so the radios are busy. Stop recording, then scan.")
        pan_stop_all(); SLICES.stop(); GPSMON.release()
        practice = bool(self.cfg.get("practice"))
        for d in radio_plugins.DRIVERS:
            if d.planned:
                continue
            try:
                r = d.detect(self.cfg, practice)
            except Exception as e:
                r = {"found": [], "note": "Looking failed: %s" % e}
            r["when"] = time.strftime("%H:%M:%S")
            self.hw_cache[d.id] = r
            try:                                           # so a missed radio can be seen in the log afterwards
                L.info("scan: %s: %d found%s" % (d.name, len(r.get("found") or []), (" (" + str(r.get("note"))[:160] + ")") if r.get("note") else ""))
            except Exception:
                pass
            # a radio the scan really found gets its tick box ticked, so it shows up in the slots' Radio chooser (2.0.0l).
            # Scan never UNticks anything (that is what "Scan and set up for me" is for), and pretend radios never tick it.
            try:
                if (not practice) and d.cfg_flag and d.id != "cat" and not self.cfg.get(d.cfg_flag) \
                        and any(f.get("ok") is not False for f in (r.get("found") or [])):
                    self.update_cfg({d.cfg_flag: True})
                    L.info("scan: %s found, so it is now ticked" % d.name)
            except Exception:
                pass
        return self.hardware_state()

    def rebuild_hardware(self):
        """One button (0.7.0): look at what is really connected, forget the radios that are not there, add the ones that are, tick
        exactly the radio types that were found, and move every slot that used a vanished radio to 'auto'.
        Returns {"summary": [plain sentences]} plus the usual hardware state."""
        if self.running():
            raise ValueError("A drive is being recorded, so the radios are busy. Stop recording, then scan.")
        if self.cfg.get("practice"):
            raise ValueError("Practice mode is on (pretend radios). Turn Practice off, then scan.")
        from radios import cat_engine as E
        state = self.scan_hardware()                      # asks every radio type what it can see (a few seconds)
        said, cfg = [], self.cfg
        ports = set(check_setup.list_serial_ports())
        raw = [e for e in (cfg.get("cat_radios") or [])]
        keep, idmap = [], {}                              # old id ("cat3") -> new id ("cat1")
        for i, e in enumerate(raw, 1):
            if not (isinstance(e, dict) and e.get("model")):
                continue
            m = E.model_by_id(e.get("model")) or {}
            nm = "%s %s" % (m.get("maker", ""), m.get("name", e.get("model")))
            port = str(e.get("port") or "").strip()
            why = ""
            if not port:
                why = "no USB port or address was set"
            elif not E.is_flex(m) and port not in ports:
                why = "its USB port %s is not there" % port
            else:
                try:
                    r = E.test_radio(e)
                except Exception as ex:
                    r = {"ok": False, "message": str(ex)}
                if not r.get("ok"):
                    why = "it did not answer (%s)" % str(r.get("message") or "no reason given")[:120]
            if why:
                said.append("Removed %s: %s." % (nm.strip(), why))
            else:
                keep.append(e); idmap["cat%d" % i] = "cat%d" % len(keep)
                said.append("Kept %s (%s): it answered." % (nm.strip(), port))
        have = {str(e.get("port") or "").split(":")[0] for e in keep}
        for f in (((self.hw_cache.get("cat") or {}).get("found") or []) + ((self.hw_cache.get("flexscan") or {}).get("found") or [])):
            a = f.get("add")
            if a and a.get("port") not in have and len(keep) < 4:
                a = dict(a); a["mode"] = "control"          # the program makes its own slice, so SmartSDR is not needed
                keep.append(a); have.add(a["port"])
                said.append("Added %s at %s (Control mode)." % (f.get("label", "a radio"), a["port"]))
        cfg["cat_radios"] = keep
        cfg["use_cat"] = bool(keep)
        gone = set()
        for d in radio_plugins.DRIVERS:
            if d.planned or not d.cfg_flag or d.id == "cat":
                continue
            n = len((self.hw_cache.get(d.id) or {}).get("found") or [])
            was = bool(cfg.get(d.cfg_flag))
            cfg[d.cfg_flag] = bool(n)
            if n and not was:
                said.append("%s found, so it is now ticked." % d.name)
            elif was and not n:
                said.append("%s not found, so it is now unticked." % d.name)
            if not n:
                gone.add(d.id)
        moved = 0
        for ch in (cfg.get("channels") or []):
            r = str(ch.get("radio") or "")
            new = r
            if r.startswith("cat") and r[3:].isdigit():
                new = idmap.get(r, "auto")
            elif r in gone or (r.startswith("rtl") and "rtl" in gone):
                new = "auto"
            if new != r:
                ch["radio"] = new
                if new == "auto":
                    moved += 1
        if moved:
            said.append("%d slot(s) used a radio that is gone; they are now set to 'auto' (pick a radio in the slot's header)." % moved)
        elif any(k != v for k, v in idmap.items()):
            said.append("Slots using a kept radio were re-pointed to its new name.")
        self.save_cfg()
        state = self.hardware_state()
        return dict(state, summary=said or ["Nothing connected was found, and nothing needed changing."])

    PERF_SPACINGS = (5, 10, 20, 50, 100)

    @staticmethod
    def max_mph(cycle_s, spacing_ft):
        """Fastest speed at which a reading round (cycle_s) still fits between two dots spacing_ft apart."""
        if not cycle_s or cycle_s <= 0:
            return None
        return round(float(spacing_ft) / (1.46667 * float(cycle_s)), 1)

    def perf_test(self):
        """Records for a few seconds (throw-away drive), times a round of readings, and works out the fastest safe speed."""
        if self.running():
            raise ValueError("A drive is being recorded. The top bar already shows the live numbers; stop recording to run the test.")
        c = self.cfg
        keep = {k: c.get(k) for k in ("sample_mode", "interval_s", "auto_pause", "route_name")}
        c.update(sample_mode="time", interval_s=0.5, auto_pause=False, route_name="SetupTest")
        st, name, err = {}, None, ""
        try:
            self.start()
            name = self.active_csv
            need = 8                                 # 8 dots = 8 timed rounds of readings
            t0 = time.time()
            while time.time() - t0 < 40:
                time.sleep(0.5)
                if not self.running():
                    raise ValueError(self.explain_radio(self.log_tail()) or "The logger stopped right away.")
                s2 = self.logger_status()
                if s2:
                    st = s2
                    if st.get("cycle_s") and int(st.get("rows") or 0) >= need:
                        break
        except ValueError as e:
            err = str(e)
        finally:
            name = self.stop() or name
            c.update(keep)
            if name:
                try:
                    self.delete_drive(name)             # the test drive is not kept
                except Exception:
                    pass
        if err:
            raise ValueError(err)
        cyc = st.get("cycle_s")
        gps_ok = st.get("sats") is not None or st.get("pos") is not None
        problems, good = [], []
        if not cyc:
            problems.append("No readings were taken in 40 seconds. The most common reason is no GPS position yet: "
                            "give the GPS a clear view of the sky (or use Practice mode) and try again.")
        sats, hd = st.get("sats"), st.get("hdop")
        if cyc:
            if sats is not None and sats < 5:
                problems.append("Only %s GPS satellites. 6 or more is better for steady dots." % sats)
            elif sats is not None:
                good.append("GPS: %s satellites%s." % (sats, ", HDOP %s" % hd if hd is not None else ""))
            h = st.get("radio_health") or {}
            if h.get("overload"):
                problems.append("The Hermes reported OVERLOAD. Lower its gain, then test again.")
            rp = h.get("recent_packets") or 0
            if rp and (h.get("recent_lost") or 0) > 0.02 * rp:
                problems.append("The Hermes is losing network packets (%d of %d). Use a direct network cable." % (h.get("recent_lost"), rp))
            for l in st.get("last") or []:
                good.append("Slot %d: %.3f MHz read OK (%.1f dB)." % (int(l.get("ch", 0)) + 1, l.get("mhz", 0), l.get("level", 0)))
            if cyc > 1.5:
                problems.append("One round of readings takes %.2f s, which is slow. Fewer slots, or a smaller measure width, speeds it up." % cyc)
        result = {"cycle_s": cyc, "when": time.strftime("%Y-%m-%d %H:%M"), "slots": len(st.get("last") or []),
                  "sats": sats, "hdop": hd, "practice": bool(c.get("practice")),
                  "table": [{"ft": f, "mph": self.max_mph(cyc, f)} for f in self.PERF_SPACINGS] if (cyc and not c.get("practice")) else [],
                  "radios": sorted({self.radio_label(x.get("radio")) for x in self.slot_summary() if x.get("on")}),
                  "good": good, "problems": problems,
                  "verdict": ("bad" if (not cyc or any("OVERLOAD" in x or "losing" in x for x in problems)) else
                              ("warn" if problems else "good"))}
        if c.get("practice") and cyc:
            result["note"] = "Practice mode: the radios are pretend, so these timings are not real. Run the test again with the real radios."
        self.update_cfg({"perf": result})
        return result

    # ---- drives
    def meta_path(self, csv_path):
        return csv_path[:-4] + ".meta.json"

    def read_meta(self, csv_path):
        try:
            with open(self.meta_path(csv_path)) as f:
                return json.load(f)
        except Exception:
            return {}

    def drive_info(self, path):
        st = os.stat(path)
        key = (st.st_mtime, st.st_size)
        hit = self._cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        times, pts, freqs = [], [], set()
        last_t = None
        slotfreqs, radios, guess = {}, set(), None
        try:
            with open(path, newline="") as f:
                for r in csv.DictReader(f):
                    try:
                        t = (r.get("pos_time_utc") or "").strip() or r["time_utc"]     # one dot = one position
                        fq = float(r["freq_mhz"])
                        freqs.add(fq)
                        sl, rd = (r.get("slot") or "").strip(), (r.get("radio") or "").strip()
                        if not sl:                          # an older drive: work the slot out from its info file
                            if guess is None:
                                guess = make_map.infer_slots(path)
                            g = guess.get(round(fq, 6))
                            if g:
                                sl, rd = str(g[0]), g[1]
                        if sl.isdigit():
                            lst = slotfreqs.setdefault(sl, [])
                            if round(fq, 6) not in lst:
                                lst.append(round(fq, 6))
                        if rd:
                            radios.add(rd)
                        if t != last_t:
                            last_t = t
                            times.append(t)
                            pts.append((float(r["lat"]), float(r["lon"])))
                    except (KeyError, ValueError):
                        continue
        except Exception:
            pass
        meters = sum(dist_m(a, b) for a, b in zip(pts, pts[1:]))
        info = {"dots": len(pts), "freqs": sorted(freqs), "miles": round(meters / 1609.344, 2),
                "slotfreqs": slotfreqs, "radios": sorted(radios),
                "first": times[0] if times else "", "size_kb": round(st.st_size / 1024, 1)}
        self._cache[path] = (key, info)
        return info

    def drives(self):
        out = []
        files = [f for f in os.listdir(self.drives_dir) if f.lower().endswith(".csv")]
        for fn in sorted(files, reverse=True):
            path = os.path.join(self.drives_dir, fn)
            meta = self.read_meta(path)
            recording = self.running() and fn == self.active_csv
            info = ({"dots": None, "freqs": [], "miles": None, "first": "", "size_kb": round(os.path.getsize(path) / 1024, 1)}
                    if recording else self.drive_info(path))
            out.append(dict(info, file=fn, name=meta.get("name") or fn[:-4], notes=meta.get("notes", ""),
                            setup=self.setup_text(meta),
                            recording=recording, practice=fn.endswith("_PRACTICE.csv"),
                            modified=datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")))
        return out

    @staticmethod
    def setup_text(meta):
        """A short line for the drives list: the gains the drive was recorded with."""
        st = meta.get("settings") or {}
        if not st:
            return ""
        bits = []
        radios = {str(c.get("radio")) for c in meta.get("slots", [])}
        if "hl2" in radios and st.get("hl2_gain_db") is not None:
            bits.append("Hermes %+d dB" % int(st["hl2_gain_db"]))
        if "sdrplay" in radios and st.get("if_gain_db") is not None:
            bits.append("SDRplay IF %s / RF %s" % (st["if_gain_db"], st.get("rf_gain_state")))
        rg = st.get("rtl_gain_db") or {}
        for r in sorted(radios):
            if r.startswith("rtl"):
                bits.append("RTL-SDR %s %s dB" % (r[3:], rg.get(r, 30)))
        txt = ", ".join(bits)
        if meta.get("changes"):
            txt += " (gain changed %d time%s during the drive)" % (len(meta["changes"]), "" if len(meta["changes"]) == 1 else "s")
        return txt

    def maps(self):
        out = []
        for fn in sorted(os.listdir(self.maps_dir), key=lambda f: os.path.getmtime(os.path.join(self.maps_dir, f)),
                         reverse=True):
            if fn.lower().endswith(".html"):
                p = os.path.join(self.maps_dir, fn)
                out.append({"file": fn, "size_kb": round(os.path.getsize(p) / 1024),
                            "modified": datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M")})
        return out

    def exports(self):
        return [{"file": fn, "size_kb": round(os.path.getsize(os.path.join(self.exports_dir, fn)) / 1024)}
                for fn in sorted(os.listdir(self.exports_dir), reverse=True)]

    # ---- actions
    def make_map(self, files, title=None, spacing_ft=None, pick="peak", filters=None):
        paths = [safe_name(f, self.drives_dir, (".csv",)) for f in files]
        if not paths:
            raise ValueError("Choose at least one drive.")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        if len(paths) == 1:
            base = os.path.basename(paths[0])[:-4]
            meta = self.read_meta(paths[0])
            title = title or meta.get("name") or base
        else:
            base = f"combined_{stamp}"
            title = title or f"Combined map ({len(paths)} drives)"
        sp = self._clean_spacing(spacing_ft)
        pick = "average" if pick == "average" else "peak"
        flt = make_map.clean_filters(filters)
        out = os.path.join(self.maps_dir, base + (("_%gft" % sp) if sp else "") + make_map.filter_tag(flt) + "_map.html")
        out, counts, info = make_map.build_map(paths, out, title, sp, pick, flt)
        return {"map": os.path.basename(out), "counts": counts, "hot": len(info["hot"]),
                "hot_places": info["hot"][:3], "marks": info.get("marks", 0), "flat": info["flat"], "filters": info["filters"]}

    def quick_map(self, spacing_ft=None, pick="peak"):
        """One-press map: the drive being recorded right now (a map of what is saved so far), or else the newest
        drive. All slots, the dot spacing the person has chosen in the Drives box."""
        name, live = None, False
        if self.running() and self.active_csv:
            name, live = self.active_csv, True
        else:
            files = [f for f in os.listdir(self.drives_dir) if f.lower().endswith(".csv")]
            real = [f for f in files if not f.endswith("_PRACTICE.csv")]
            pool = files if self.cfg.get("practice") or not real else real
            if pool:
                name = sorted(pool, reverse=True)[0]
        if not name:
            raise ValueError("There is no drive yet. Press Start logging (or try Practice mode) first.")
        title = None
        if live:
            title = (self.read_meta(os.path.join(self.drives_dir, name)).get("name") or name[:-4]) + " (so far)"
        r = self.make_map([name], title, spacing_ft, pick)
        r.update({"drive": name, "live": live})
        return r

    @staticmethod
    def _clean_spacing(v):
        """Map-time dot spacing in feet (None = show every reading as recorded)."""
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        if v <= 0:
            return None
        return min(max(v, 2.0), 5280.0)

    def make_kml(self, fname, spacing_ft=None, pick="peak", filters=None):
        path = safe_name(fname, self.drives_dir, (".csv",))
        sp = self._clean_spacing(spacing_ft)
        flt = make_map.clean_filters(filters)
        out = os.path.join(self.exports_dir, os.path.basename(path)[:-4] + (("_%gft" % sp) if sp else "") + make_map.filter_tag(flt) + ".kml")
        make_map.export_kml([path], out, title=self.read_meta(path).get("name") or os.path.basename(path),
                            spacing_ft=sp, pick="average" if pick == "average" else "peak", filters=flt)
        return out

    def backup(self):
        out = os.path.join(self.backups_dir, "nt_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".zip")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for folder in ("Drives", "Maps", "Exports"):
                for root, _, fs in os.walk(C.sub_dir(folder)):
                    for fn in fs:
                        p = os.path.join(root, fn)
                        z.write(p, os.path.relpath(p, self.data))
        return out

    def delete_drive(self, fname):
        path = safe_name(fname, self.drives_dir, (".csv",))
        if self.running() and fname == self.active_csv:
            raise ValueError("Stop logging before deleting this drive.")
        os.remove(path)
        mp = self.meta_path(path)
        if os.path.exists(mp):
            os.remove(mp)
        self._cache.pop(path, None)

    def set_meta(self, fname, name, notes):
        path = safe_name(fname, self.drives_dir, (".csv",))
        meta = self.read_meta(path)
        meta["name"], meta["notes"] = name, notes
        with open(self.meta_path(path), "w") as f:
            json.dump(meta, f, indent=2)

    def demo(self):
        """Run the simulated drive to completion at full speed and make a map from it."""
        settings_file = os.path.join(self.settings_dir, "practice_settings.json")
        port = free_port(LOGGER_PORT + 5)
        cmd = [python_exe(), "-u", os.path.join(HERE, "nt_logger.py"), "--gps", "sim", "--sdr", "sim",
               "--outdir", self.drives_dir, "--settings", settings_file, "--port", str(port),
               "--local-only", "--name", "Demo drive"]
        kw = {"creationflags": 0x08000000} if C.IS_WIN else {}
        r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=120, **kw)
        csvs = sorted((f for f in os.listdir(self.drives_dir) if "Demo-drive" in f and f.endswith(".csv")), reverse=True)
        if r.returncode != 0 or not csvs:
            raise ValueError("The practice drive failed: " + (r.stderr or r.stdout)[-300:])
        res = self.make_map([csvs[0]], "PRACTICE - simulated drive (not real data)")
        res["drive"] = csvs[0]
        return res

    # ---- email
    def terminal_restart(self):
        """3.0.0x (Mac): macOS sometimes blocks the background copy of the program from the local network
        ("No route to host" to a radio that SmartSDR reaches fine). A copy started from Terminal is allowed, because
        Terminal can show macOS's permission question. Write a small starter and open it in Terminal; it closes the
        background copy, then runs the program inside Terminal."""
        if not C.IS_MAC:
            return {"ok": False, "error": "This fix is only for the Mac."}
        import shlex
        py = sys.executable
        script = os.path.join(self.data, "Start_RFI_Trail_in_Terminal.command")
        job = "com.kw4ex.rfitrail"
        text = ("#!/bin/bash\n"
                "# Made by RFI Trail. Starts the program from Terminal, which macOS lets use the local network.\n"
                "# keep the window out of sight: minimise it a moment after it opens (Terminal stays running in the Dock)\n"
                "( sleep 1; /usr/bin/osascript -e 'tell application \"Terminal\" to set miniaturized of (every window whose name contains \"Start_RFI_Trail_in_Terminal\") to true' >/dev/null 2>&1 ) &\n"
                "clear\n"
                "echo 'RFI Trail is restarting through Terminal.'\n"
                "echo 'If macOS asks whether Terminal may find devices on your local network, press Allow.'\n"
                "echo 'Leave Terminal running while you use RFI Trail. It closes by itself when the program closes.'\n"
                "echo\n"
                "export NT_VIA_TERMINAL=1\n"
                "cd %s || exit 1\n"
                "( %s nt_app.py --stop >/dev/null 2>&1 & )\n"
                "sleep 1\n"
                "launchctl bootout \"gui/$(id -u)/%s\" >/dev/null 2>&1\n"
                "launchctl remove %s >/dev/null 2>&1\n"
                "sleep 3\n"
                "%s nt_app.py\n"
                "# close this window a moment after the shell has ended, from a separate session, so that Terminal has\n"
                "# no running process left to ask about (no 'terminate running processes?' question)\n"
                "%s -c \"import subprocess;subprocess.Popen(['/usr/bin/osascript','-e','delay 2','-e','tell application \\\"Terminal\\\" to close (every window whose name contains \\\"Start_RFI_Trail_in_Terminal\\\")'],start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\" >/dev/null 2>&1\n"
                "exit 0\n") % (shlex.quote(HERE), shlex.quote(py), job, job, shlex.quote(py), shlex.quote(py))
        try:
            with open(script, "w") as f:
                f.write(text)
            os.chmod(script, 0o755)
            subprocess.Popen(["open", "-g", "-j", "-a", "Terminal", script], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            return {"ok": False, "error": "Could not open Terminal: %s" % e}
        return {"ok": True, "file": script}

    def local_network_blocked(self):
        """3.0.0zg (Mac): at start-up, can this copy reach the Flex it is set to use? A refusal like 'No route to host' (or
        'not permitted') to an address SmartSDR can reach means macOS is blocking the background copy."""
        for r in (self.cfg.get("cat_radios") or []):
            ip = str((r or {}).get("port") or "").strip()
            if not str((r or {}).get("model") or "").lower().startswith("flex") or not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
                continue
            try:
                socket.create_connection((ip, 4992), timeout=1.5).close()
            except OSError as e:
                if getattr(e, "errno", None) in (65, 1):
                    return "Could not connect to the Flex at %s ([Errno %s] %s)" % (ip, e.errno, e.strerror)
            except Exception:
                pass
        return ""

    def startup_terminal_restart(self):
        """Called before the browser page is opened: if macOS blocks this background copy, restart through Terminal now, so
        the person sees one clean start (no page that opens, closes and opens again). True = restarting, do not open the page."""
        try:
            if not C.IS_MAC or os.environ.get("NT_VIA_TERMINAL") == "1" or not self.cfg.get("auto_terminal_fix", True):
                return False
            msg = self.local_network_blocked()
            return bool(msg and self.auto_terminal_fix(msg))
        except Exception:
            return False

    AUTO_FIX_NOTE = "Restarting through Terminal automatically now; this page reloads by itself."

    def auto_terminal_fix(self, msg):
        """3.0.0zg (Mac): when the radio cannot be reached because macOS blocks the background copy from the local
        network, do the Terminal restart by itself, once (never in a loop). Returns the note to show, or ''."""
        try:
            m = str(msg or "")
            if not (C.IS_MAC and ("Errno 65" in m or "No route to host" in m)):
                return ""
            if os.environ.get("NT_VIA_TERMINAL") == "1":      # already running from Terminal: a real address problem
                return ""
            if not self.cfg.get("auto_terminal_fix", True):
                return ""
            if getattr(self, "_auto_fix_done", False):           # once for each start of the program
                return ""
            stamp = os.path.join(self.settings_dir, "auto_terminal_fix.txt")
            now = time.time()
            try:
                last = float(open(stamp).read().strip() or 0)
            except Exception:
                last = 0.0
            if now - last < 60:                                # a second copy asking within a minute: no loop
                return ""
            self._auto_fix_done = True
            with open(stamp, "w") as f:
                f.write(str(now))
            L.info("macOS is blocking the local network for this copy: restarting through Terminal automatically")
            r = self.terminal_restart()
            return self.AUTO_FIX_NOTE if r.get("ok") else ""
        except Exception:
            return ""

    def email(self, fname, to, zip_it=True, subject=None, body=None, method=None):
        path = safe_name(fname, self.maps_dir, (".html",))
        attach = path
        if zip_it:
            attach = os.path.join(self.exports_dir, os.path.basename(path)[:-5] + ".zip")
            with zipfile.ZipFile(attach, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(path, os.path.basename(path))
        subject = subject or "RFI Trail: " + os.path.basename(path)[:-9]
        body = body or ("Attached is an RFI Trail. Open the file in any web browser "
                        "(Safari, Chrome, Edge). Blue dots are weak signal, red dots are strong. "
                        "Tap a dot for details." + (" Unzip it first." if zip_it else ""))
        method = method or self.cfg.get("email_method", "auto")
        ok = False
        try:
            if method in ("default", "gmail"):
                pass                                   # the person chose a program that cannot take an attachment by itself: skip the automatic step
            elif C.IS_MAC:
                script = ('on run argv\n'
                          'tell application "Mail"\n'
                          'set m to make new outgoing message with properties {subject:item 1 of argv, '
                          'content:(item 2 of argv) & return & return, visible:true}\n'
                          'tell m\n'
                          'if (item 3 of argv) is not "" then make new to recipient at end of to recipients '
                          'with properties {address:item 3 of argv}\n'
                          'tell content to make new attachment with properties {file name:(POSIX file (item 4 of argv))} '
                          'at after the last paragraph\n'
                          'end tell\nactivate\nend tell\nend run')
                r = subprocess.run(["osascript", "-e", script, subject, body, to or "", attach],
                                   capture_output=True, text=True, timeout=30)
                ok = r.returncode == 0
            elif C.IS_WIN:
                ps = os.path.join(self.settings_dir, "mail_outlook.ps1")
                with open(ps, "w") as f:
                    f.write("$o = New-Object -ComObject Outlook.Application\n$m = $o.CreateItem(0)\n"
                            "$m.Subject = $args[0]\n$m.Body = $args[1]\nif ($args[2]) { $m.To = $args[2] }\n"
                            "$m.Attachments.Add($args[3]) | Out-Null\n$m.Display()\n")
                r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps,
                                    subject, body, to or "", attach], capture_output=True, text=True, timeout=40,
                                   creationflags=0x08000000)
                ok = r.returncode == 0
        except Exception:
            ok = False
        if ok:
            return {"method": "mail-app", "file": os.path.basename(attach),
                    "message": "A new email opened with the file attached. Check it and press Send."}
        # Fallback that always works: open a blank draft and show the file so it can be dragged in
        from urllib.parse import quote
        if method == "gmail":
            webbrowser.open("https://mail.google.com/mail/?view=cm&fs=1&to=%s&su=%s&body=%s" % (quote(to or ""), quote(subject), quote(body)))
            what = "Gmail opened in your browser with a blank email"
        else:
            webbrowser.open(f"mailto:{quote(to or '')}?subject={quote(subject)}&body={quote(body)}")
            what = "A blank email opened in your computer's email program"
        open_path(attach, reveal=True)
        why = "" if method in ("default", "gmail") else "Your email program could not be controlled automatically. "
        return {"method": "fallback", "file": os.path.basename(attach),
                "message": why + what + " and the file is shown in a folder window: drag the file into the email (it is called %s)." % os.path.basename(attach)}


APP = App()


# ----------------------------------------------------------------------------
# The live GPS reader for the Hardware window and the top bar (used when NOT recording; while recording
# the logger owns the GPS and the numbers come from its status instead).
# ----------------------------------------------------------------------------
class GpsMonitor:
    IDLE_S = 45                       # let go of the GPS this long after the page stops asking

    def __init__(self):
        self.gps, self.spec, self.last_poll = None, None, 0.0
        self.hold = False                 # True while a check / test / scan needs the GPS port to itself
        self.lock = threading.Lock()

    def release(self):
        with self.lock:
            g, self.gps, self.spec = self.gps, None, None
        if g is not None and hasattr(g, "stop") and callable(g.stop) and not isinstance(g.stop, (tuple, type(None))):
            try:
                g.stop()
            except Exception:
                pass

    def _watch(self):
        while True:
            time.sleep(5)
            if self.gps is None:
                return
            if time.time() - self.last_poll > self.IDLE_S:
                self.release()
                return

    def info(self):
        if APP.running():
            self.release()
            st = APP.logger_status() or {}
            pos = st.get("pos") or [None, None]
            age = st.get("gps_age_s")
            ok = pos[0] is not None and (age is None or age < 5)
            return {"source": "recording", "state": "fix" if ok else "nofix", "lat": pos[0], "lon": pos[1],
                    "sats": st.get("sats"), "hdop": st.get("hdop"), "age_s": age,
                    "speed_mph": st.get("speed_mph"), "status": st.get("gps_status", "")}
        try:
            spec = APP.gps_spec()
        except ValueError as e:
            return {"source": "none", "state": "notset", "status": str(e)}
        if APP.starting or self.hold:
            return {"source": "busy", "state": "busy", "status": "the GPS is being used by a test or the recording start..."}
        import nt_logger as RL
        with self.lock:
            if self.gps is None or self.spec != spec:
                old = self.gps
                if spec == "sim":
                    self.gps = RL.SimGps()
                else:
                    self.gps = RL.NmeaGps(spec)
                    self.gps.start()
                self.spec = spec
                threading.Thread(target=self._watch, daemon=True).start()
                if old is not None and hasattr(old, "stop"):
                    try:
                        old.stop()
                    except Exception:
                        pass
            g = self.gps
        self.last_poll = time.time()
        fix = g.latest()
        status = getattr(g, "status", "")
        extra = {"types": dict(getattr(g, "types", {}) or {}), "recent": list(getattr(g, "recent", []) or []),
                 "rmc_a": getattr(g, "rmc_a", 0), "rmc_v": getattr(g, "rmc_v", 0)}
        if str(spec).startswith("udp:"):                                  # the app needs THIS computer's address and the port
            extra["udp_port"] = int(str(spec).split(":")[1])
            now = time.time()
            if now - getattr(self, "_ips_t", 0) > 30:
                try:
                    import gps_detect
                    self._ips = gps_detect._local_ips()
                except Exception:
                    self._ips = []
                self._ips_t = now
            extra["ips"] = list(getattr(self, "_ips", []))
        if getattr(g, "lines", 0) and fix is not None and time.time() - fix.t_rx >= 5:
            status = RL.gps_stale_message(time.time() - fix.t_rx, g.update_interval() if hasattr(g, "update_interval") else None)
        elif getattr(g, "lines", 0) and fix is None and getattr(g, "rmc_a", 0) == 0 and getattr(g, "rmc_v", 0) > 0:
            status = RL.gps_nofix_message(spec)
        elif getattr(g, "lines", 0) and fix is None and getattr(g, "rmc_a", 0) + getattr(g, "rmc_v", 0) == 0:
            status = ("Connected and receiving %s, but no RMC (position) sentence yet. In the GPS app turn on RMC / GPRMC." %
                      (", ".join(sorted(getattr(g, "types", {}) or {})) or "data"))
        if fix is None:
            return {"source": "monitor", "state": "nofix", "lat": None, "lon": None, "sats": getattr(g, "sats", None),
                    "hdop": getattr(g, "hdop", None), "age_s": None, "speed_mph": None, "status": status,
                    "lines": getattr(g, "lines", 0), **extra}
        age = 0.0 if spec == "sim" else round(max(0.0, time.time() - fix.t_rx), 1)
        return {"source": "monitor", "state": "fix" if age < 5 else "nofix", "lat": round(fix.lat, 6), "lon": round(fix.lon, 6),
                "sats": fix.sats, "hdop": fix.hdop, "age_s": age, "speed_mph": round(fix.speed_mps * 2.23694, 1),
                "status": status, "lines": getattr(g, "lines", 0), **extra}


GPSMON = GpsMonitor()


def _files_stamp():
    """Newest change time of the program's own files, to notice when new files were installed while it runs."""
    now = time.time()
    c = _files_stamp.cache
    if now - c[0] < 4.0:
        return c[1]
    newest = 0.0
    try:
        for n in os.listdir(HERE):
            if n.endswith((".py", ".html")):
                newest = max(newest, os.path.getmtime(os.path.join(HERE, n)))
    except OSError:
        pass
    _files_stamp.cache = (now, newest)
    return newest


_files_stamp.cache = (0.0, 0.0)
_STARTED_STAMP = _files_stamp()


# ----------------------------------------------------------------------------
# Web server
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "RFI_Trail"

    def log_message(self, *a):
        pass

    # --- security: only this computer, or a phone that has the secret link
    def _loopback(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _authorized(self):
        host = C.host_only(self.headers.get("Host"))
        if self._loopback():
            return host in ("localhost", "127.0.0.1", "[::1]", "")        # also stops "DNS rebinding" from other web sites
        if not APP.cfg.get("phone_access", True):                       # 2.0.0e: switched off = a phone or tablet is refused straight away
            return False
        cookie = self.headers.get("Cookie") or ""
        q = parse_qs(urlparse(self.path).query)
        tok = str(APP.cfg["token"])
        ck = next((c.strip()[3:] for c in cookie.split(";") if c.strip().startswith("nt=")), "")
        return secrets.compare_digest(ck.encode(), tok.encode()) or secrets.compare_digest(q.get("t", [""])[0].encode(), tok.encode())

    def _send(self, code, body, ctype="application/json", extra=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj))

    def _fail(self, msg, code=400):
        self._json({"ok": False, "error": str(msg)}, code)

    # --- GET
    def do_GET(self):
        if not self._authorized():
            return self._send(403, "Forbidden. Open the link shown in the RFI Trail window.", "text/plain")
        note_client(self.headers.get("X-NT-Client"))
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        extra = {}
        if secrets.compare_digest(q.get("t", [""])[0].encode(), str(APP.cfg["token"]).encode()):
            extra["Set-Cookie"] = f"nt={APP.cfg['token']}; Path=/; SameSite=Strict; HttpOnly"
        try:
            if path == "/":
                with open(os.path.join(HERE, "panel.html"), encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8", extra)
            if path == "/phone":                       # 2.0.0g: the page built for a phone or tablet
                with open(os.path.join(HERE, "phone.html"), encoding="utf-8") as f:
                    return self._send(200, f.read().replace("@VERSION@", C.VERSION), "text/html; charset=utf-8", extra)
            if path == "/help":
                with open(os.path.join(HERE, "guide.html"), encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8", extra)
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path == "/api/ping":
                return self._json({"app": "nt", "version": C.VERSION, "logging": APP.running(),
                                   "stale": _files_stamp() > _STARTED_STAMP + 1.0})
            if path == "/api/state":
                return self._json(self.full_state())
            if path == "/api/live":
                return self._json(self.live_state())
            if path == "/api/mute":                    # master mute, shared by every open browser tab
                return self._json({"ok": True, "mute": bool(MUTE_ALL[0])})
            if path == "/api/rtl_usb":                 # "Watch the USB ports": is a dongle visible right now?
                import rtl_diag
                return self._json(rtl_diag.watch_usb())
            if path == "/api/rtl_install":             # progress of the one-click driver install
                import rtl_diag
                st = rtl_diag.INSTALL
                return self._json({"ok": True, "running": st["running"], "done": st["done"], "success": st["ok"], "log": st["log"][-1500:]})
            if path == "/api/keepalive":               # 2.0.0j: a page hidden behind another window still says "I am here" so the radio is not let go
                try:
                    now = time.time()
                    if getattr(SLICES, "running", False):
                        SLICES.last_poll = now
                    for _p in pan_all():
                        if getattr(_p, "running", False):
                            _p.last_poll = now
                except Exception:
                    pass
                return self._json({"ok": True})
            if path == "/api/gps":                     # live GPS for the top bar and the Hardware window
                return self._json({"ok": True, **GPSMON.info()})
            if path == "/api/hardware":
                return self._json({"ok": True, **APP.hardware_state()})
            if path == "/api/track":                   # the dots of the drive in progress (for the live track map)
                after = int((q.get("after") or ["0"])[0] or 0)
                if not APP.running():
                    return self._json({"pts": [], "total": 0, "marks": [], "running": False})
                try:
                    return self._json(dict(APP.logger_call("/track?after=%d" % after, timeout=2.0), running=True))
                except Exception:
                    return self._json({"pts": [], "total": 0, "marks": [], "running": True})
            if path == "/api/drives":
                return self._json({"drives": APP.drives(), "maps": APP.maps(), "exports": APP.exports()})
            if path == "/api/pan/frame":
                after = int((q.get("after") or ["-1"])[0] or -1)
                if APP.running() and ((q.get("radio") or [""])[0] or "sdrplay") not in getattr(APP, "panel_radios", ()):      # logging: show the logger's own band picture (3.0.0e: not for a radio whose live view the logger reads from; that keeps its own picture)
                    try:
                        j = APP.logger_call("/spectrum?after=%d" % after, timeout=1.0)
                    except Exception:
                        j = {"same": True, "seq": after}
                    out = {"ok": True, "running": True, "viewonly": True, "logging": True,
                           "practice": bool(APP.cfg.get("practice")), "error": ""}
                    out.update(j)
                    return self._json(out)
                return self._json(pan_for((q.get("radio") or [""])[0]).get_frame(after))
            if path == "/api/audio_tune":
                return self._json({"ok": True, "tune": C.audio_tune(), "default": C.AUDIO_TUNE_DEFAULT})
            if path == "/api/slices/audio":
                ch = int((q.get("ch") or ["0"])[0] or 0)
                after = int((q.get("after") or ["0"])[0] or 0)
                if APP.running() and not SLICES.running:
                    try:
                        data, hd = APP.logger_raw("/slice_audio?ch=%d&after=%d" % (ch, after), timeout=1.0)
                    except Exception:
                        data, hd = b"", {}
                    return self._send(200, data, "application/octet-stream",
                                      {"X-Seq": str(hd.get("X-Seq", after)), "X-Rate": str(hd.get("X-Rate", 12000))})
                import hl2_audio
                data, last = hl2_audio.SND.audio(SLICES.pos(ch), after)
                return self._send(200, data, "application/octet-stream",
                                  {"X-Seq": str(last), "X-Rate": str(hl2_audio.AUDIO_RATE)})
            if path == "/api/slices":
                if APP.running() and not SLICES.running:                      # logging: the logger supplies every channel's picture (3.0.0f: not when the control panel keeps the radios open)
                    try:
                        j = APP.logger_call("/slices", timeout=1.0)
                    except Exception:
                        j = {"frames": [], "health": {}}
                    return self._json(dict({"ok": True, "running": True, "logging": True, "error": "", "cfg": APP.slot_cfg()}, **j))
                j = SLICES.get(); j["warn"] = {**APP.slot_warn, **(j.get("warn") or {})}
                return self._json(dict(j, cfg=APP.slot_cfg()))
            if path == "/api/logs/tail":
                return self._json({"ok": True, "lines": L.tail(int((q.get("n") or ["60"])[0] or 60)), "dir": L.log_dir()})
            if path == "/api/rec/list":
                return self._json({"ok": True, "recording": REC.status(), "files": APP.recordings()})
            if path.startswith("/recordings/"):
                name = unquote(path[len("/recordings/"):])
                p = safe_name(name, APP.rec_dir, (".wav",))
                with open(p, "rb") as f:
                    data = f.read()
                total = len(data)
                hdr = {"Accept-Ranges": "bytes"}
                if q.get("download"):
                    hdr["Content-Disposition"] = f'attachment; filename="{os.path.basename(p)}"'
                rng = self.headers.get("Range", "")
                if rng.startswith("bytes=") and total:
                    a, _, b2 = rng[6:].partition("-")
                    try:
                        start = int(a) if a else max(0, total - int(b2))
                        end = int(b2) if (a and b2) else total - 1
                    except ValueError:
                        start, end = 0, total - 1
                    end = min(end, total - 1)
                    if start > end:
                        return self._send(416, "", "text/plain", {"Content-Range": "bytes */%d" % total})
                    hdr["Content-Range"] = "bytes %d-%d/%d" % (start, end, total)
                    return self._send(206, data[start:end + 1], "audio/wav", hdr)
                return self._send(200, data, "audio/wav", hdr)
            if path == "/api/pan/audio":
                data, last = pan_for((q.get("radio") or [""])[0]).get_audio(int((q.get("after") or ["0"])[0] or 0))
                return self._send(200, data, "application/octet-stream",
                                  {"X-Seq": str(last), "X-Rate": str(C_AUDIO_RATE)})
            if path == "/api/blockers":
                return self._json(device_guard.find_blockers())
            if path == "/api/ports":
                return self._json({"ports": check_setup.list_serial_ports()})
            if path == "/api/cat/flex_find":             # Flex radios announce themselves on the network once a second
                from radios import flex_api
                try:
                    st = {}
                    found = flex_api.find_radios(3.5, stats=st)
                    return self._json({"radios": found, "error": "" if found else flex_api.why_none(st.get("heard", 0))})
                except flex_api.FlexError as e:
                    return self._json({"radios": [], "error": str(e)})
            if path == "/api/cat/models":                # the radio list for the setup window
                from radios import cat_engine
                j = cat_engine.load_models()
                return self._json({"models": [{k: m.get(k) for k in ("id", "maker", "name", "dialect", "baud", "civ_addr", "freq_digits", "notes", "verified", "source")} for m in j["models"]],
                                   "baud_choices": j.get("baud_choices", [])})
            if path in ("/help_engine.js", "/help_panel.js"):                 # the context help (the ? key), 0.8.0
                with open(os.path.join(HERE, path[1:]), "rb") as f:
                    return self._send(200, f.read(), "text/javascript; charset=utf-8", {"Cache-Control": "no-store"})
            if path in ("/vendor/leaflet.js", "/vendor/leaflet.css"):        # the map library, for the live track map
                with open(os.path.join(HERE, "vendor", path.rsplit("/", 1)[1]), "rb") as f:
                    return self._send(200, f.read(), "text/javascript" if path.endswith(".js") else "text/css")
            if path.startswith("/maps/"):
                name = unquote(path[len("/maps/"):])
                p = safe_name(name, APP.maps_dir, (".html",))
                with open(p, "rb") as f:
                    data = f.read()
                if b"/*nt-big*/" not in data and b"</style>" in data:        # maps made before 0.7.0p get the larger, bolder text too
                    data = data.replace(b"</style>", make_map.MAP_BIG_CSS.encode("utf-8") + b"</style>", 1)
                if b"/*nt-help*/" not in data and b"</body>" in data:
                    data = data.replace(b"</body>", make_map.help_block().encode("utf-8") + b"</body>", 1)
                hdr = {}
                if q.get("zip"):                                              # 3.0.0w: the same map, zipped (email systems often block .html files)
                    import io
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                        z.writestr(os.path.basename(p), data)
                    hdr["Content-Disposition"] = f'attachment; filename="{os.path.basename(p)[:-5]}.zip"'
                    return self._send(200, buf.getvalue(), "application/zip", hdr)
                if q.get("download"):
                    hdr["Content-Disposition"] = f'attachment; filename="{os.path.basename(p)}"'
                return self._send(200, data, "text/html; charset=utf-8", hdr)
            if path.startswith("/exports/"):
                name = unquote(path[len("/exports/"):])
                p = safe_name(name, APP.exports_dir, (".kml", ".zip", ".csv"))
                with open(p, "rb") as f:
                    data = f.read()
                return self._send(200, data, "application/octet-stream",
                                  {"Content-Disposition": f'attachment; filename="{os.path.basename(p)}"'})
            if path.startswith("/drives/"):
                name = unquote(path[len("/drives/"):])
                p = safe_name(name, APP.drives_dir, (".csv",))
                with open(p, "rb") as f:
                    data = f.read()
                return self._send(200, data, "text/csv",
                                  {"Content-Disposition": f'attachment; filename="{os.path.basename(p)}"'})
            return self._send(404, "Not found", "text/plain")
        except ValueError as e:
            return self._fail(e, 404)
        except (ConnectionError, BrokenPipeError, TimeoutError):
            return                      # the browser closed or reloaded the page mid-answer: nothing to report
        except Exception as e:
            L.exception("request %s" % self.path.split("?")[0])
            return self._fail(e, 500)

    # --- POST
    def do_POST(self):
        if not self._authorized() or self.headers.get("X-NT") != "1":
            return self._send(403, "Forbidden", "text/plain")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._fail("bad request")
        if n < 0 or n > 5_000_000:
            return self._send(413, "Request too large", "text/plain")
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            return self._fail("bad request")
        path = urlparse(self.path).path
        if path == "/api/bye":                                   # a panel page was closed
            drop_client(self.headers.get("X-NT-Client"))
            return self._json({"ok": True})
        note_client(self.headers.get("X-NT-Client"))
        hold = path in ("/api/check", "/api/fulltest", "/api/gps_detect", "/api/gps_iphone", "/api/perftest", "/api/hardware/scan", "/api/hardware/rebuild")
        if hold:
            GPSMON.hold = True
            GPSMON.release()
        try:
            return self._json(self.route_post(path, body))
        except ValueError as e:
            return self._fail(self._with_auto_fix(e))
        except (ConnectionError, BrokenPipeError, TimeoutError):
            return                      # the browser closed or reloaded the page mid-answer: nothing to report
        except Exception as e:
            L.exception("request %s" % path)
            return self._fail(self._with_auto_fix(f"{type(e).__name__}: {e}"), 500)
        finally:
            if hold:
                GPSMON.hold = False

    def _with_auto_fix(self, e):
        m = str(e)
        note = APP.auto_terminal_fix(m)
        return m + " " + note if note else m

    def route_post(self, path, b):
        if path == "/api/mute":
            MUTE_ALL[0] = bool((b or {}).get("mute"))
            return {"ok": True, "mute": MUTE_ALL[0]}
        if path == "/api/config":
            moved = []
            if isinstance(b.get("channels"), list):
                b = dict(b); b["channels"], moved = one_slot_per_dongle(b["channels"])
            if isinstance(b.get("radio_cal"), dict):                  # 3.0.0b: a slot uses the calibration of the radio it is set to
                rc = {}
                for k2, v2 in b["radio_cal"].items():
                    try:
                        rc[str(k2)] = round(float(v2), 2)
                    except (TypeError, ValueError):
                        pass
                b = dict(b, radio_cal=rc)
                if isinstance(b.get("channels"), list):
                    b["channels"] = [dict(ch, cal_db=rc[str(ch.get("radio"))]) if isinstance(ch, dict) and str(ch.get("radio")) in rc else ch
                                     for ch in b["channels"]]
            APP.update_cfg(b)
            return {"ok": True, "moved": moved}
        if path == "/api/cat/test":                  # the Test button for one CAT radio
            from radios import cat_engine
            if APP.running() or APP.starting:
                raise ValueError("A drive is being recorded, so the radios are busy. Stop recording, then test.")
            SLICES.stop(); pan_stop_all()                # the live view may hold the cable
            ent = {"model": str(b.get("model") or ""), "port": str(b.get("port") or ""), "baud": b.get("baud") or 0,
                   "civ_addr": str(b.get("civ_addr") or ""), "mode": "control" if str(b.get("mode")) == "control" else "follow"}
            if APP.cfg.get("practice"):
                return {"ok": True, "message": "Practice mode: the test is skipped (nothing is connected).", "practice": True}
            r = cat_engine.test_radio(ent)
            if not r.get("ok"):
                r["error"] = r.get("message") or "The radio did not answer."       # shown as it is (otherwise the page says only 'Something went wrong')
            return r
        if path == "/api/pan/start":
            _r = str(b.get("radio") or "sdrplay")
            if (APP.running() or APP.starting) and not (_r == "sdrplay" or _r in C.RTL_IDS):
                raise ValueError("Stop logging first. The radio can only do one job at a time.")       # (3.0.0d: the SDRplay and the dongles keep their live view while logging)
            if str(b.get("radio") or "sdrplay") in C.RTL_IDS:
                if not APP.cfg.get("use_rtl") and not APP.cfg.get("practice"):
                    raise ValueError("The listening view uses the RTL-SDR dongle, which is not ticked in 'Your radios'.")
            elif not APP.cfg.get("use_sdrplay", True) and not APP.cfg.get("practice"):
                raise ValueError("The listening panadapter uses the SDRplay radio, which is not ticked in 'Your radios'. "
                                 "Use the Slots above to watch your frequencies (or Thetis / SDR Console to listen).")
            _pan = pan_for(b.get("radio"))
            _pan.start(b, bool(APP.cfg.get("practice")))
            return {"ok": True, "radio": _pan.name}
        if path == "/api/slices/latest":          # 3.0.0f: the logger asks for the newest readings of the Hermes / ANAN / CAT channels
            if not SLICES.running:
                raise ValueError("The live view for these radios is not running.")
            res = SLICES.latest_for(str(b.get("radio") or ""), b.get("channels") or [])
            out = []
            for lv, t, fr in res:
                it = {"level": lv, "t": t}
                if fr:
                    it.update(lo=float(fr[0]), rate=int(fr[1]), spec=base64.b64encode(np.asarray(fr[2], np.float32).tobytes()).decode())
                out.append(it)
            return {"ok": True, "results": out, "health": SLICES.health, "note": ""}
        if path == "/api/radio/measure":          # 3.0.0d: the logger asks the live view's radio for a channel's level (it never opens the radio itself)
            _pan = pan_for(b.get("radio"))
            r = _pan.measure(float(b["freq_hz"]), float(b["bw_hz"]))
            return {"ok": True, "level": r["level"], "lo": r["lo"], "rate": r["rate"], "retuned": r["retuned"],
                    "spec": base64.b64encode(np.asarray(r["spec"], np.float32).tobytes()).decode()}
        if path == "/api/pan/watch":              # while logging: choose which frequency to watch (-1 = none)
            if not APP.running():
                raise ValueError("Start logging first. (To listen, use Start panadapter instead.)")
            APP.logger_call("/pan", {"channel": int(b.get("channel", -1))}, timeout=3)
            return {"ok": True}
        if path == "/api/gain":                   # attenuation, also while driving
            cf = APP.cfg                            # each radio's setting changes on its own: anything not sent stays as it was
            a = int(min(max(int(b.get("if_gain_db", cf.get("if_gain_db", 40))), 20), 59))
            r = int(min(max(int(b.get("rf_gain_state", cf.get("rf_gain_state", 0))), 0), 27))
            h = int(min(max(int(b.get("hl2_gain_db", cf.get("hl2_gain_db", 15))), -12), 48))
            APP.update_cfg({"if_gain_db": a, "rf_gain_state": r, "hl2_gain_db": h})
            sent = {k: v for k, v in (("if_gain_db", a), ("rf_gain_state", r), ("hl2_gain_db", h)) if k in b}
            if isinstance(b.get("rtl_gain_db"), dict):           # RTL-SDR dongles: one tuner gain each
                rg = dict(cf.get("rtl_gain_db") or {})
                for k2, v2 in b["rtl_gain_db"].items():
                    if k2 in RTL_IDS:
                        rg[k2] = int(min(max(int(v2), 0), 49))
                APP.update_cfg({"rtl_gain_db": rg})
                sent["rtl_gain_db"] = rg
            if APP.running():
                APP.logger_call("/set", sent or {"if_gain_db": a, "rf_gain_state": r, "hl2_gain_db": h}, timeout=3)
            elif SLICES.running:
                SLICES.set(gain=sent or {"if_gain_db": a, "rf_gain_state": r, "hl2_gain_db": h})
            return {"ok": True, "if_gain_db": a, "rf_gain_state": r, "hl2_gain_db": h}
        if path == "/api/spacing":                # dot spacing, also while driving
            sp = min(max(2.0, float(b.get("spacing_ft", 10))), 5280.0)
            mode = "time" if b.get("sample_mode") == "time" else "distance"
            iv = min(max(0.5, float(b.get("interval_s", 5))), 3600.0)
            APP.update_cfg({"spacing_ft": sp, "sample_mode": mode, "interval_s": iv})
            if APP.running():
                APP.logger_call("/set", {"spacing_ft": sp, "sample_mode": mode, "interval_s": iv}, timeout=3)
            return {"ok": True, "spacing_ft": sp, "sample_mode": mode, "interval_s": iv}
        if path == "/api/pan/set":
            pan_for(b.get("radio")).set(b)
            return {"ok": True}
        if path == "/api/clientlog":
            msg = str(b.get("msg", ""))[:600]
            if msg:
                L.error("browser window: %s%s" % (msg, ("  at " + str(b.get("where", ""))[:200]) if b.get("where") else ""))
            return {"ok": True}
        if path == "/api/logs/bundle":
            out = L.make_bundle()
            open_path(out, reveal=True)
            return {"ok": True, "file": os.path.basename(out), "dir": os.path.dirname(out)}
        if path == "/api/rec/start":
            _pan = pan_for(b.get("radio"))
            if APP.running() or not _pan.running:
                raise ValueError("Start the panadapter first (recording saves what you hear, and you cannot listen while logging).")
            if REC.active():
                raise ValueError("Already recording.")
            REC.owner = _pan
            p = _pan.params
            mode = str(p.get("mode", "AM"))
            name = "%s_%.4fMHz_%s.wav" % (time.strftime("%Y-%m-%d_%H%M%S"), float(p.get("tune", 0)) / 1e6, mode)
            REC.start(os.path.join(APP.rec_dir, name))
            return {"ok": True, "file": name}
        if path == "/api/rec/stop":
            r = REC.stop()
            return {"ok": True, "result": r}
        if path == "/api/rec/delete":
            name = os.path.basename(str(b.get("file", "")))
            if REC.active() and REC.status().get("file") == name:
                raise ValueError("Stop recording first.")
            os.remove(safe_name(name, APP.rec_dir, (".wav",)))
            return {"ok": True}
        if path == "/api/radio/find":             # look for a Hermes Lite 2 on the network
            ip = str(b.get("ip", "")).strip()
            found = hl2.discover(ip or None, timeout=3.0)
            if found:
                APP.update_cfg({"hl2_ip": found[0]["ip"]})
            return {"ok": True, "found": found}
        if path == "/api/slices/start":
            if (APP.running() or APP.starting) and not SLICES.running:
                raise ValueError("Logging is running or starting, so the slots are shown from the logger.")
            if SLICES.running and not b.get("force"):          # another browser tab already started it
                return {"ok": True, "radio": SLICES.name}
            c = APP.cfg
            SLICES.start(bool(c.get("practice")), APP.clean_channels(b.get("channels") or c["channels"], for_slices=True),
                         c.get("hl2_ip", ""), int(c.get("hl2_rate", 96000)),
                         {"if_gain_db": int(c["if_gain_db"]), "rf_gain_state": int(c["rf_gain_state"]),
                          "hl2_gain_db": int(c.get("hl2_gain_db", 15)), "view_speed": c.get("hl2_speed", "normal"),
                          "rtl_gain_db": dict(c.get("rtl_gain_db") or {}), "cat_radios": list(c.get("cat_radios") or [])})
            return {"ok": True, "radio": SLICES.name}
        if path == "/api/rtl/list":                   # which RTL-SDR dongles are plugged in (the Radio chooser's RTL-SDR 1..4 follow this order)
            if APP.cfg.get("practice"):
                return {"ok": True, "dongles": [{"serial": "SIM0000%d" % k, "label": "Pretend RTL-SDR %d" % k} for k in (1, 2, 3, 4)], "note": "Practice mode: four pretend dongles.", "dup": False}
            import nt_logger as RL
            lst, note = RL.rtl_list()
            ser = [d["serial"] for d in lst]
            return {"ok": True, "dongles": lst, "note": note, "dup": len(ser) != len(set(ser)) or "" in ser}
        if path == "/api/slices/speed":               # runtime choice: how often the Hermes pictures refresh
            v = b.get("speed") if b.get("speed") in ("smooth", "normal", "light") else "normal"
            APP.update_cfg({"hl2_speed": v})
            SLICES.set(gain={"view_speed": v})
            return {"ok": True, "speed": v}
        if path == "/api/slices/set":
            if SLICES.running and b.get("channels"):
                chans = APP.clean_channels(b["channels"], for_slices=True)
                opened = getattr(getattr(SLICES, "sdr", None), "radios", None)      # radios opened at Start
                failed = getattr(getattr(SLICES, "sdr", None), "failed", None) or {}   # radios that tried to open at Start and could not (an unplugged ANAN, say)
                if opened and not APP.cfg.get("practice"):
                    for ch in chans:
                        if ch["radio"] not in opened and ch["radio"] not in failed and not ch.get("skip"):    # needs a radio never tried yet: restart the view
                            # (a radio that already failed to open is NOT retried on every click: that restarted the Flex each time, 0.5.0a)
                            c = APP.cfg
                            SLICES.start(False, chans, c.get("hl2_ip", ""), int(c.get("hl2_rate", 96000)),
                                         {"if_gain_db": int(c["if_gain_db"]), "rf_gain_state": int(c["rf_gain_state"]),
                                          "hl2_gain_db": int(c.get("hl2_gain_db", 15)), "view_speed": c.get("hl2_speed", "normal"),
                                          "rtl_gain_db": dict(c.get("rtl_gain_db") or {}), "cat_radios": list(c.get("cat_radios") or [])})
                            return {"ok": True, "restarted": True}
                SLICES.set(channels=chans)
            return {"ok": True}
        if path == "/api/audio_tune":                      # the sound settings (2.0.0a): saved to a small file both programs read
            v = C.audio_tune_save(C.AUDIO_TUNE_DEFAULT if b.get("reset") else {**C.audio_tune(), **{k: b[k] for k in C.AUDIO_TUNE_DEFAULT if k in b}})
            return {"ok": True, "tune": v}
        if path == "/api/slices/listen":
            ch = int(b.get("channel", 0))
            if APP.running() and not SLICES.running:
                APP.logger_call("/slice_listen", b, timeout=3)
            else:
                if not SLICES.running:
                    raise ValueError("Start the slices preview (or logging) first.")
                import hl2_audio
                hl2_audio.SND.listen(SLICES.pos(ch), bool(b.get("on")), b.get("mode"), b.get("bw"), b.get("agc"))
            return {"ok": True}
        if path == "/api/flex_jacks":
            import json as _j
            fp = os.path.join(C.sub_dir("Settings"), "flex_jacks_mute.json")
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            if "mute" in b:
                with open(fp, "w", encoding="utf-8") as f:
                    _j.dump({"mute": bool(b.get("mute"))}, f)
            try:
                cur = bool(_j.load(open(fp, encoding="utf-8")).get("mute"))
            except Exception:
                cur = False
            return {"ok": True, "mute": cur}
        if path == "/api/slices/radio_mute":
            if APP.running() and not SLICES.running:
                APP.logger_call("/slice_radio_mute", b, timeout=5)
            else:
                if not SLICES.running:
                    raise ValueError("Start the slices preview (or logging) first.")
                import hl2_audio
                hl2_audio.SND.radio_mute(SLICES.pos(int(b.get("channel", 0))), bool(b.get("on")))
            return {"ok": True}
        if path == "/api/slices/sound_mode":
            if APP.running() and not SLICES.running:
                APP.logger_call("/slice_mode", b, timeout=3)
            else:
                import hl2_audio
                hl2_audio.SND.set_mode(SLICES.pos(int(b.get("channel", 0))), b.get("mode"), b.get("bw"), b.get("agc"))
            return {"ok": True}
        if path == "/api/slices/rec":
            ch = int(b.get("channel", 0))
            if APP.running() and not SLICES.running:
                j = APP.logger_call("/slice_rec", b, timeout=3)
                return {"ok": True, "file": (j or {}).get("file", "")}
            if not SLICES.running:
                raise ValueError("Start the slices preview (or logging) first.")
            import hl2_audio
            chans = APP.cfg.get("channels", [])
            mhz = chans[ch]["mhz"] if 0 <= ch < len(chans) else 0
            name = hl2_audio.SND.record(SLICES.pos(ch), bool(b.get("on")), "slice%d_%sMHz" % (ch + 1, mhz),
                                        b.get("mode"), b.get("bw"), b.get("agc"))
            return {"ok": True, "file": name or ""}
        if path == "/api/slices/stop":
            SLICES.stop()
            return {"ok": True}
        if path == "/api/pan/findgain":              # Find best gain (a dongle): a few seconds
            if APP.running() or APP.starting:
                raise ValueError("Stop logging first. The radio can only do one job at a time.")
            return dict({"ok": True}, **pan_for(b.get("radio")).find_gain())
        if path == "/api/pan/stop":
            if b.get("all"):
                pan_stop_all()
            else:
                pan_for(b.get("radio")).stop()
            return {"ok": True}
        if path == "/api/start":
            APP.update_cfg(b)
            APP.start()
            return {"ok": True}
        if path == "/api/apply":                 # change frequencies while logging
            APP.update_cfg(b)
            chans = APP.clean_channels(APP.cfg["channels"])
            if APP.running():
                need = sorted({ch["radio"] for ch in chans})
                have = getattr(APP, "active_radios", need)
                missing = [r for r in need if r not in have]
                if missing and not APP.cfg.get("practice"):
                    raise ValueError("That change needs the %s, which was not in use when this drive started. "
                                     "Stop logging, then start again." %
                                     ("Hermes Lite 2" if missing[0] == "hl2" else ("RTL-SDR %s" % missing[0][-1]) if missing[0] in RTL_IDS else "SDRplay"))
                if SLICES.running:
                    APP.sync_slices(APP.cfg["channels"])                      # 3.0.0f: the control panel's live view follows the slots too
                APP.logger_call("/set", {"channels": chans, "spacing_ft": float(APP.cfg["spacing_ft"]),
                                         "sample_mode": APP.cfg.get("sample_mode", "distance"),
                                         "interval_s": float(APP.cfg.get("interval_s", 5))}, timeout=3)
            return {"ok": True}
        if path == "/api/mark":                  # "Mark this spot" while driving
            if not APP.running():
                raise ValueError("Start logging first: a spot can only be marked while a drive is being recorded.")
            r = APP.logger_call("/mark", {"note": str(b.get("note", ""))[:200]}, timeout=3)
            return {"ok": True, "mark": r.get("mark")}
        if path == "/api/pause":
            upd = {}
            if "auto_pause" in b:
                upd["auto_pause"] = bool(b["auto_pause"])
            if "auto_pause_s" in b:
                upd["auto_pause_s"] = min(max(3.0, float(b["auto_pause_s"] or 10)), 600.0)
            if upd:
                APP.update_cfg(upd)
            if APP.running():
                if upd:
                    APP.logger_call("/set", upd, timeout=3)
                if not upd or "paused" in b or b.get("resume"):
                    body = {}
                    if "paused" in b:
                        body["paused"] = bool(b["paused"])
                    if b.get("resume"):
                        body["resume"] = True
                        body["paused"] = False
                    APP.logger_call("/pause", body, timeout=3)
            return {"ok": True}
        if path == "/api/stop":
            name = APP.stop()
            res = {"ok": True, "drive": name}
            if name and APP.cfg.get("auto_map"):
                try:
                    res.update(APP.make_map([name]))
                except ValueError as e:
                    res["map_error"] = str(e)
            return res
        if path == "/api/map":
            return dict(ok=True, **APP.make_map(b.get("files", []), b.get("title"), b.get("spacing_ft"), b.get("pick", "peak"), b.get("filters")))
        if path == "/api/quickmap":
            return dict(ok=True, **APP.quick_map(b.get("spacing_ft"), b.get("pick", "peak")))
        if path == "/api/kml":
            out = APP.make_kml(b.get("file", ""), b.get("spacing_ft"), b.get("pick", "peak"), b.get("filters"))
            return {"ok": True, "file": os.path.basename(out)}
        if path == "/api/drive/meta":
            APP.set_meta(b.get("file", ""), str(b.get("name", ""))[:80], str(b.get("notes", ""))[:2000])
            return {"ok": True}
        if path == "/api/drive/delete":
            APP.delete_drive(b.get("file", ""))
            return {"ok": True}
        if path == "/api/open_folder":
            folder = {"data": APP.data, "drives": APP.drives_dir, "maps": APP.maps_dir,
                      "exports": APP.exports_dir, "backups": APP.backups_dir,
                      "recordings": APP.rec_dir, "logs": L.log_dir()}.get(b.get("which"), APP.data)
            ok = open_path(folder)
            return {"ok": ok, "error": "" if ok else OPEN_ERR or "The computer would not open the folder."}
        if path == "/api/terminal_restart":
            return APP.terminal_restart()
        if path == "/api/reveal":
            kind = b.get("kind")
            folder = {"map": APP.maps_dir, "drive": APP.drives_dir, "export": APP.exports_dir,
                      "rec": APP.rec_dir}.get(kind)
            if not folder:
                raise ValueError("unknown kind")
            p = os.path.join(folder, os.path.basename(b.get("file", "")))
            if not os.path.exists(p):
                raise ValueError("File not found")
            ok = open_path(p, reveal=True)
            return {"ok": ok, "error": "" if ok else OPEN_ERR or "The computer would not show the file."}
        if path == "/api/email":
            m = str(b.get("method") or "")
            if m in ("auto", "default", "gmail"):
                APP.update_cfg({"email_method": m})
            return dict(ok=True, **APP.email(b.get("file", ""), str(b.get("to", "")).strip(),
                                             bool(b.get("zip", True)), method=m or None))
        if path == "/api/backup":
            out = APP.backup()
            open_path(out, reveal=True)
            return {"ok": True, "file": os.path.basename(out)}
        if path == "/api/demo":
            return dict(ok=True, **APP.demo())
        if path == "/api/hardware/rebuild":
            return {"ok": True, **APP.rebuild_hardware()}
        if path == "/api/hardware/scan":
            return {"ok": True, **APP.scan_hardware()}
        if path == "/api/perftest":
            pan_stop_all(); SLICES.stop(); GPSMON.release()
            return {"ok": True, "perf": APP.perf_test()}
        if path in ("/api/check", "/api/fulltest", "/api/gps_detect", "/api/rtl_diag"):
            pan_stop_all(); SLICES.stop(); GPSMON.release()
        if path == "/api/check":
            if APP.running():
                return {"ok": True, "results": [{"name": "Logging", "status": "info",
                        "message": "Stop logging first, then run the check (the radio is busy while logging)."}]}
            spec = None
            if b.get("test_gps"):
                try:
                    spec = APP.gps_spec()
                except ValueError as e:
                    return {"ok": True, "results": [{"name": "GPS", "status": "fix", "message": str(e)}]}
            return {"ok": True, "results": check_setup.run_checks(spec)}
        if path == "/api/rtl_diag":                  # "Check my dongle" (Hardware setup)
            if APP.running():
                return {"ok": True, "answer": "Stop logging first, then check the dongle (the radio is busy while logging).", "checks": [], "fixes": [], "dongle_ok": False}
            import rtl_diag
            return rtl_diag.run(APP.cfg)
        if path == "/api/rtl_fix":                   # one-click fixes from the dongle check
            import rtl_diag
            fx = str(b.get("fix", ""))
            if fx == "use_dongle":
                c = APP.cfg
                other = any(c.get(k) for k in ("use_hl2", "use_anan", "use_cat"))
                upd = {"use_rtl": True}
                if not other:
                    upd["use_sdrplay"] = False
                APP.update_cfg(upd)
                return {"ok": True, "set": upd}
            if fx == "install_drivers":
                st = rtl_diag.install_start()
                return {"ok": True, "running": st["running"], "log": st["log"]}
            raise ValueError("unknown fix")
        if path == "/api/free_devices":
            if APP.running():
                return {"ok": True, "closed": [], "note": "Stop logging first."}
            pids = [int(x) for x in b.get("pids", []) if str(x).isdigit()]
            return {"ok": True, "closed": device_guard.close_pids(pids, force=bool(b.get("force")))}
        if path == "/api/fulltest":
            if APP.running():
                return {"ok": True, "results": [{"step": "Full test", "status": "info",
                        "message": "Stop logging first; the radio is busy while logging."}]}
            cmd = [python_exe(), "-u", os.path.join(HERE, "full_test.py"), "--json"]
            if APP.cfg.get("gps_mode") == "iphone":
                cmd.append("--iphone")
            kw = {"creationflags": 0x08000000} if C.IS_WIN else {}
            try:
                r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=170, **kw)
                items = json.loads(r.stdout.strip().splitlines()[-1])
            except Exception as e:
                items = [{"step": "Full test", "status": "fix", "message": f"The test could not run: {e}"}]
            return {"ok": True, "results": items}
        if path == "/api/gps_iphone":                      # "Find my iPhone": test the GPS2IP connection and say what was found
            GPSMON.release(); time.sleep(0.5)               # the live monitor's own connection must be closed first (some apps serve one at a time)
            res = gps_detect.find_iphone(str(b.get("host") or ""), int(b.get("port") or 11123), scan=bool(b.get("scan", True)), budget_s=20)
            return {"ok": True, **{("found" if k == "ok" else k): v for k, v in res.items()}}
        if path == "/api/gps_detect":
            if APP.running():
                return {"ok": True, "found": [], "note": "Stop logging first, then press Find my GPS."}
            res = gps_detect.find_gps(budget_s=45, listen=2.5)
            return {"ok": True, **res}
        if path in ("/api/quit", "/api/restart"):
            pan_stop_all(); SLICES.stop()
            APP.stop()
            if not b.get("keep_others"):                    # 3.0.0h: a new copy asking this one to close must not be killed too
                kill_stray_copies()                          # 0.4.0f: no old copy may be left holding the radio
            port = APP.port
            kick = None
            if path == "/api/restart" and sys.platform == "darwin":
                # 2.0.0i: on the Mac the program runs as a macOS background job, and macOS removes any helper left behind
                # when the program exits, so the little launcher below never got to start the new copy. Ask macOS itself
                # to restart the job instead (it stops this copy and starts a new one).
                try:
                    lab = os.environ.get("XPC_SERVICE_NAME", "")
                    tgt = "gui/%d/%s" % (os.getuid(), lab)
                    if lab and lab not in ("0",) and not lab.startswith("application.") and \
                       subprocess.run(["launchctl", "print", tgt], capture_output=True, timeout=5).returncode == 0:
                        kick = tgt
                except Exception:
                    kick = None
            if path == "/api/restart" and not kick:          # start a fresh copy a few seconds after this one has gone
                try:
                    args0 = [a for a in sys.argv[1:] if a != "--no-browser"]
                    launcher = ("import subprocess,sys,time\ntime.sleep(3)\n"
                                "fl=0x10 if sys.platform=='win32' else 0\n"
                                "subprocess.Popen([sys.executable,'-u',%r]+%r,creationflags=fl,start_new_session=(sys.platform!='win32'))\n"
                                % (os.path.abspath(__file__), args0))
                    kw = {}
                    if sys.platform == "win32":
                        kw["creationflags"] = 0x00000008 | 0x00000200      # detached, own process group
                    else:
                        kw["start_new_session"] = True
                    subprocess.Popen([sys.executable, "-c", launcher], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, **kw)
                except Exception as e:
                    print("Restart could not be prepared:", e, flush=True)
            def _finish():
                close_browser_tabs(port)
                time.sleep(0.4)
                if kick:
                    try:
                        subprocess.run(["launchctl", "kickstart", "-k", kick], timeout=20)   # stops this copy and starts a fresh one
                    except Exception as e:
                        print("Restart through launchctl failed:", e, flush=True)
                os._exit(0)
            threading.Thread(target=_finish, daemon=True).start()
            threading.Timer((30.0 if kick else 12.0) if C.IS_MAC else 0.4, lambda: os._exit(0)).start()   # safety net
            return {"ok": True}
        raise ValueError("unknown request")

    # --- state
    def live_state(self):
        st = APP.logger_status()
        dead = APP.proc is not None and APP.proc.poll() is not None
        if dead and getattr(APP, "_crash_logged", None) is not APP.proc:
            APP._crash_logged = APP.proc
            L.error("The logger stopped unexpectedly (exit code %s). Its last messages:\n%s" % (APP.proc.poll(), APP.explain_radio(APP.log_tail(12))))
        return {"logging": APP.running(), "logger": st, "version": C.VERSION,
                "stale": _files_stamp() > _STARTED_STAMP + 1.0,       # newer program files were installed while this ran
                "log_tail": APP.explain_radio(APP.log_tail(6)) if (dead or not st) and APP.proc else "",
                "crashed": dead}

    def full_state(self):
        warns = []

        def safe(label, fn, default):
            try:
                return fn()
            except Exception as e:                       # never let one part blank the whole page
                msg = str(e)
                if isinstance(e, PermissionError) and C.IS_MAC:
                    msg += (" (macOS is blocking this program from that folder. Documents, Desktop and Downloads are protected. "
                            "Open System Settings > Privacy & Security > Full Disk Access and switch on Terminal, "
                            "or tell KW4EX.)")
                if isinstance(e, ImportError) and "numpy" in str(e):
                    import platform
                    msg += (f" [This program is running as '{platform.machine()}'. On an Apple-silicon Mac it must run as arm64; "
                            "close RFI Trail and open it again from the Desktop icon, or run the installer again.]")
                L.warn(f"{label}: {msg}")
                warns.append(f"{label}: {msg}")
                return default

        phone = safe("phone address", lambda: f"http://{__import__('nt_logger').lan_ip()}:{APP.port}/phone?t={APP.cfg['token']}", "")
        return {"version": C.VERSION, "platform": "mac" if C.IS_MAC else "windows" if C.IS_WIN else "linux",
                "data_dir": APP.data, "allow_shared_radios": ALLOW_SHARED, "cfg": {k: v for k, v in APP.cfg.items() if k != "token"},
                "ports": safe("USB ports", check_setup.list_serial_ports, []),
                "phone_url": phone if APP.cfg.get("phone_access") else "",
                "phone_restart": bool(APP.cfg.get("phone_access")) and not getattr(APP, "bound_all", False),
                "phone_qr": safe("phone QR code", lambda: phone_qr_svg(phone), "") if (phone and APP.cfg.get("phone_access")) else "",
                "drives": safe("recorded drives", APP.drives, []), "maps": safe("maps", APP.maps, []),
                "exports": safe("exports", APP.exports, []),
                "live": safe("status", self.live_state, {"logging": False, "logger": None, "log_tail": "", "crashed": False}),
                "warnings": warns}


def phone_qr_svg(url):
    """The iPhone address as a QR code (SVG text), made here so it works with no internet."""
    import qrcodegen
    qr = qrcodegen.QrCode.encode_text(url, qrcodegen.QrCode.Ecc.MEDIUM)
    n, b = qr.get_size(), 4
    d = "".join("M%d,%dh1v1h-1z" % (x + b, y + b) for y in range(n) for x in range(n) if qr.get_module(x, y))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges">'
            '<rect width="100%%" height="100%%" fill="#fff"/><path d="%s" fill="#000"/></svg>') % (n + 2 * b, n + 2 * b, d)


def serve(port):
    host = "0.0.0.0"          # 2.0.0h: always listening, so turning phone access on never needs a restart; _authorized() refuses every other computer while it is off
    srv = ThreadingHTTPServer((host, port), Handler)
    APP.server, APP.port = srv, port
    APP.bound_all = (host == "0.0.0.0")
    return srv


def _install_exit_notes():
    """2.0.0b: write down WHY the program stops: a stop signal, a normal close, or a crash inside a radio library.
    A "hang-up" signal (sent by some systems when the icon that started the program finishes) is noted and ignored,
    so the program keeps running."""
    import atexit
    import faulthandler
    import signal
    try:
        faulthandler.enable(file=open(os.path.join(L.log_dir(), "crash_trace.txt"), "a"), all_threads=True)
    except Exception:
        pass

    def _name(num):
        try:
            return signal.Signals(num).name
        except Exception:
            return str(num)

    def _hup(num, frame):
        L.info("a hang-up signal (%s) was received and ignored; the program keeps running" % _name(num))

    def _who():
        """Who might have sent the stop signal: the programs that are running at this moment."""
        try:
            r = subprocess.run(["ps", "-axo", "pid=,ppid=,etime=,command="], capture_output=True, text=True, timeout=3)
            keep = [x.strip()[:200] for x in r.stdout.splitlines()
                    if any(k in x for k in ("nt_app", "nt_logger", "launcher", "pkill", "kill", "launchctl", "arch ", "RFI Trail"))
                    and " ps -axo" not in x]
            return " | ".join(keep[:12])
        except Exception:
            return "(could not list programs)"

    def _term(num, frame):
        L.info("the program was told to stop (signal %s). my pid %d, parent %d. Running now: %s"
               % (_name(num), os.getpid(), os.getppid(), _who()))
        raise SystemExit(0)

    for nm, fnc in (("SIGHUP", _hup), ("SIGTERM", _term)):
        try:
            signal.signal(getattr(signal, nm), fnc)
        except Exception:
            pass
    try:
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)       # a closed output pipe must not stop the program
    except Exception:
        pass
    atexit.register(lambda: L.info("the program has closed"))


# 2.0.0q: one slot per dongle. A dongle (or the SDRplay) can only run one live view, and starting a second one on the same dongle crashed the
# program on Windows. So a radio chosen in one slot cannot be chosen in another. "Start_RFI_Trail_Testing.bat" (or --allow-shared-radios)
# removes the rule, for testing.
ALLOW_SHARED = os.environ.get("RFI_TRAIL_SHARED_RADIOS", "") == "1"


def one_slot_per_dongle(channels):
    """Returns (channels, moved): a dongle named by more than one slot stays with the first slot; the others become 'auto'."""
    if ALLOW_SHARED or not isinstance(channels, list):
        return channels, []
    seen, moved, out = {}, [], []
    for k, ch in enumerate(channels):
        r = str((ch or {}).get("radio") or "")
        if r in C.RTL_IDS and isinstance(ch, dict):
            if r in seen:
                ch = dict(ch, radio="auto")
                moved.append((k + 1, r, seen[r] + 1))
                L.warn("slot %d was set to %s, which slot %d already uses; moved to auto (one slot per dongle)" % (k + 1, r, seen[r] + 1))
            else:
                seen[r] = k
        out.append(ch)
    return out, moved


def _three_buttons(title, msg, labels):
    """A small window with three buttons (tkinter). Returns the index of the pressed button, or None if it was closed. Raises if tkinter is missing."""
    import tkinter as tk
    res = {"v": None}
    root = tk.Tk(); root.title(title); root.attributes("-topmost", True); root.resizable(False, False)
    tk.Label(root, text=msg, justify="left", padx=20, pady=16, font=("Segoe UI", 10)).pack()
    row = tk.Frame(root); row.pack(pady=(0, 14))
    def pick(i):
        res["v"] = i; root.destroy()
    for i, t in enumerate(labels):
        tk.Button(row, text=t, width=18, command=lambda i=i: pick(i)).pack(side="left", padx=6)
    root.update_idletasks()
    root.geometry("+%d+%d" % ((root.winfo_screenwidth() - root.winfo_width()) // 2, (root.winfo_screenheight() - root.winfo_height()) // 3))
    root.mainloop()
    return res["v"]


def ask_already_running(ping):
    """3.0.0h: RFI Trail was started while it is already running. Ask what to do. Returns 'quit' (close it and stop), 'close' (close it and start a new one),
    'show' (just show the running one) or 'none'. A drive that is being logged is never closed.
    NT_ALREADY_CHOICE=show|close|quit answers without a window (for tests)."""
    forced = os.environ.get("NT_ALREADY_CHOICE")
    logging_now = bool(ping.get("logging"))
    if forced:
        return "show" if (logging_now or forced not in ("close", "quit")) else forced
    ver = ping.get("version") or "?"
    if logging_now:
        msg = ("RFI Trail %s is already running and is logging a drive, so it will not be closed.\n\nThe running program will be shown." % ver)
    else:
        msg = "RFI Trail %s is already running.\n\nWhat would you like to do?" % ver
    try:
        if logging_now and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "RFI Trail", 0x00000040 | 0x00040000)
            return "show"
        if os.name == "nt":
            try:
                i = _three_buttons("RFI Trail", msg, ["Close", "Close & Restart", "Just show running program"])
                return {0: "quit", 1: "close", 2: "show"}.get(i, "none")
            except Exception:
                import ctypes                               # no tkinter: Yes = close and restart, No = just show, Cancel = close only
                r = ctypes.windll.user32.MessageBoxW(0, msg + "\n\nYes = Close && Restart\nNo = Just show running program\nCancel = Close", "RFI Trail", 0x00000003 | 0x00000020 | 0x00040000)
                return {6: "close", 7: "show", 2: "quit"}.get(r, "show")
        if sys.platform == "darwin":
            btns = '"Just show running program"' if logging_now else '"Close", "Close & Restart", "Just show running program"'
            script = ('display dialog "%s" with title "RFI Trail" buttons {%s} default button "Just show running program"'
                      % (msg.replace('"', "'").replace("\n", "\\n"), btns))
            out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300).stdout
            return "close" if "Close & Restart" in out else ("quit" if "button returned:Close" in out else ("show" if "Just show" in out else "none"))
    except Exception:
        pass
    return "show"


def main():
    global ALLOW_SHARED
    ap = argparse.ArgumentParser(description="RFI Trail control panel")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--stop", action="store_true", help="close a running RFI Trail and exit")
    ap.add_argument("--allow-shared-radios", action="store_true", help="testing: let several slots use the same dongle")
    args = ap.parse_args()
    if args.allow_shared_radios:
        ALLOW_SHARED = True

    if args.stop:                         # used by Stop_RFI_Trail.bat and the uninstaller
        found = False
        for p in range(args.port, args.port + 10):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{p}/api/ping", timeout=1) as r:
                    if json.loads(r.read()).get("app") != "nt":
                        continue
                req = urllib.request.Request(f"http://127.0.0.1:{p}/api/quit", data=b"{}", method="POST",
                                             headers={"Content-Type": "application/json", "X-NT": "1"})
                urllib.request.urlopen(req, timeout=3).read()
                found = True
                print(f"RFI Trail on port {p} was closed.")
            except Exception:
                continue
        if not found:
            print("RFI Trail is not running.")
        return

    L.setup("panel")
    _install_exit_notes()

    # Started without a console window (Windows double-click)? Send messages to a log file instead.
    if sys.stdout is None or sys.stderr is None:
        logf = open(os.path.join(C.sub_dir("Settings"), "app.log"), "a", buffering=1)
        sys.stdout = sys.stdout or logf
        sys.stderr = sys.stderr or logf

    # Already running? Just show it - unless it is an out-of-date copy (new files were installed) and no drive
    # is being recorded: then close the old one so the new files are used.
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/api/ping", timeout=1) as r:
            ping = json.loads(r.read())
        if ping.get("app") == "nt" and ping.get("stale") and not ping.get("logging"):
            print("An older copy of RFI Trail is still running; closing it so the new version can start...", flush=True)
            try:
                rq = urllib.request.Request(f"http://127.0.0.1:{args.port}/api/quit", data=b"{}", method="POST",
                                            headers={"Content-Type": "application/json", "X-NT": "1"})
                urllib.request.urlopen(rq, timeout=5).read()
            except Exception:
                pass
            for _ in range(40):
                time.sleep(0.25)
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{args.port}/api/ping", timeout=0.5).read()
                except Exception:
                    break
            ping = {}
        if ping.get("app") == "nt":
            choice = ask_already_running(ping)
            if choice in ("close", "quit"):
                print("Closing the running RFI Trail%s..." % (" so a new one can start" if choice == "close" else ""), flush=True)
                try:
                    rq = urllib.request.Request(f"http://127.0.0.1:{args.port}/api/quit", data=b'{"keep_others":true}', method="POST",
                                                headers={"Content-Type": "application/json", "X-NT": "1"})
                    urllib.request.urlopen(rq, timeout=5).read()
                except Exception:
                    pass
                for _ in range(60):                       # wait until it has really gone (it lets go of the radios first)
                    time.sleep(0.25)
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{args.port}/api/ping", timeout=0.5).read()
                    except Exception:
                        break
                time.sleep(1.0)
                if choice == "quit":
                    print("RFI Trail was closed.")
                    return
            elif choice == "show":
                if not args.no_browser:
                    open_url(f"http://localhost:{args.port}/")
                print("RFI Trail is already running; opened it.")
                return
            else:
                print("RFI Trail is already running; nothing was changed.")
                return
    except Exception:
        pass

    try:                                   # close leftovers of this program that may be holding the radio/GPS
        gone = [] if os.environ.get("NT_NO_CLEANUP") else device_guard.cleanup_own_leftovers()
        if gone:
            print("Closed " + str(len(gone)) + " leftover RFI Trail helper program(s).", flush=True)
    except Exception:
        pass
    try:
        import panadapter as _pa
        _pa.kill_stale_helpers()                # 3.0.0g: end any radio helper an earlier run left behind (the program is not running twice, see above)
    except Exception:
        pass
    port = free_port(args.port)
    srv = serve(port)
    threading.Thread(target=watch_browser, daemon=True).start()
    url = f"http://localhost:{port}/"
    print(f"RFI Trail {C.VERSION} is running at {url}\nData folder: {APP.data}\nLeave this running; "
          "use the Quit button in the window (or close this) when finished.", flush=True)
    if not args.no_browser and APP.startup_terminal_restart():
        print("macOS blocks this copy from the local network: restarting through Terminal (out of sight); the page opens from there.", flush=True)
    elif not args.no_browser:
        threading.Timer(0.6, lambda: open_url(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        APP.stop()


if __name__ == "__main__":
    main()
