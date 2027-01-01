#!/usr/bin/env python3
"""
nt_logger.py  -  Drive-route RFI Trail logger
=============================================

WHAT IT DOES
  1. Reads your position from a GPS (iPhone via the GPS2IP app, or a USB GPS puck).
  2. Reads the radio signal level from an SDRplay receiver at up to 4 frequencies,
     taking turns: tune to freq 1, measure, tune to freq 2, measure, ...
  3. Every time you have moved about 10 ft, it writes one line per frequency
     into a CSV file (latitude, longitude, level).
  4. Run make_map.py afterwards to turn that CSV into a street map with colored dots.

HOW THE PROGRAM FLOWS (read this top to bottom and you have the whole program)
  main()  ->  start the GPS reader (a background thread)
          ->  open the SDR
          ->  start the little settings web page (another background thread)
          ->  loop forever:
                 take one measurement cycle (all frequencies)
                 if we moved far enough since the last saved spot -> save rows
                 handle Ctrl+C by closing the file cleanly

TEST WITHOUT HARDWARE:
  python3 nt_logger.py --gps sim --sdr sim
"""

import argparse
import csv
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

import nt_common as C
import nt_log as L

FT_PER_M = 3.28084
MPH_PER_MPS = 2.23694
KNOTS_TO_MPS = 0.514444

# ----------------------------------------------------------------------------
# SETTINGS  (shared between the measuring loop and the settings web page)
# ----------------------------------------------------------------------------
# "channels" is the list of frequencies measured in turn.
#   mhz    = center frequency to measure
#   bw_khz = width of the slice we measure (narrow = ignores nearby stations)
#   cal_db = number added to the raw reading (see README, "Calibration")
DEFAULT_SETTINGS = {
    "channels": [
        {"mhz": 3.700, "bw_khz": 5.0, "cal_db": 0.0},
        {"mhz": 7.300, "bw_khz": 5.0, "cal_db": 0.0},
        {"mhz": 148.000, "bw_khz": 10.0, "cal_db": 0.0},
    ],
    "spacing_ft": 10.0,       # save a new row each time we move this far
    "sample_mode": "distance",  # "distance" = every spacing_ft; "time" = every interval_s seconds (even standing still)
    "interval_s": 5.0,        # seconds between readings in "time" mode
    "paused": False,          # pause button on the settings page
    "auto_pause": False,      # pause by itself when the vehicle has not moved for auto_pause_s seconds (distance mode only)
    "auto_pause_s": 10.0,
    "if_gain_db": 40,         # SDRplay "IF gain reduction" (higher = less gain)
    "rf_gain_state": 0,       # SDRplay "RF gain reduction" (0 = most gain)
    "hl2_gain_db": 15,        # Hermes Lite 2 low-noise-amplifier gain, -12 to +48 dB
    "rtl_gain_db": {},        # RTL-SDR dongle tuner gain per dongle, 0 to 49 dB (default 30), for example {"rtl1": 30}
    "pan_channel": -1,        # which frequency (0-3) to show as a live spectrum; -1 = none
}
MAX_CHANNELS = 4
AUTO_PAUSE_MPS = 0.7        # slower than this (about 1.5 mph) counts as standing still


def slot_idx(ch, k):
    """The panel slot (0 to 3) a channel belongs to. A slot that is empty, off or cannot be used is left out of the radio's
    list, so a channel's position in that list is not its slot number: the "slot" it carries is (2.0.0a)."""
    try:
        return int(ch.get("slot", k + 1)) - 1
    except Exception:
        return k


def pos_of_slot(chans, slot):
    """Position in the radio's channel list of panel slot `slot` (0 to 3), or -1 when that slot is not running."""
    for i, c in enumerate(chans or []):
        if slot_idx(c, i) == int(slot):
            return i
    return -1


def sound_by_slot(chans, status):
    """The sound engine counts positions in the radio's list (a slot that cannot be used is left out), but the page counts panel
    slots. Re-key the sound status by slot number so the page sees its own slots playing (2.0.0l: with an unusable slot in the
    middle, the page never saw its sound and kept switching it off, so it cut out every 3 seconds)."""
    out = {}
    for pos, c in enumerate(chans or []):
        st = (status or {}).get(str(pos))
        if st is not None:
            out[str(slot_idx(c, pos))] = st
    for k, v in (status or {}).items():          # anything not matched keeps its own key
        if k not in out and not any(str(slot_idx(c, p)) == k or str(p) == k for p, c in enumerate(chans or [])):
            out[k] = v
    return out


def _iso_ms(t=None):
    """UTC time as text with milliseconds, e.g. 2026-11-14T03:21:07.482Z"""
    d = datetime.fromtimestamp(time.time() if t is None else t, timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


PAN_DB_LO, PAN_DB_HI = -120.0, 0.0
SLOT_DB_LO, SLOT_DB_HI = -150.0, 0.0     # value range of the bytes in the slot panels
PAN_FRAME = {"seq": 0, "f": None, "lock": threading.Lock(), "all": {}}


def band_shift_hz(ch):
    """Where the measured band sits relative to the tuned frequency, for the slot's mode: the band is bw wide and
    lies BELOW the frequency for LSB, ABOVE it for USB, and is centred on it for AM, SAM and NFM."""
    mode = str(ch.get("mode") or "AM").upper()
    bw = float(ch.get("bw_khz") or 5.0) * 1e3
    return -bw / 2.0 if mode == "LSB" else (bw / 2.0 if mode == "USB" else 0.0)


def publish_spectrum(lo_hz, rate, spec, tune_hz, bw_hz, level_db, idx, radio=""):
    """Keep the newest band picture so the control panel can show it while logging."""
    import base64
    db = 10.0 * np.log10(np.asarray(spec, dtype=np.float64) + 1e-12)
    b = np.clip((db - PAN_DB_LO) * (255.0 / (PAN_DB_HI - PAN_DB_LO)), 0, 255).astype(np.uint8)
    with PAN_FRAME["lock"]:
        PAN_FRAME["seq"] += 1
        PAN_FRAME["f"] = {"seq": PAN_FRAME["seq"], "center": float(lo_hz), "rate": int(rate), "tune": float(tune_hz),
                          "bw": float(bw_hz), "channel": int(idx), "smeter": round(float(level_db), 1),
                          "db_lo": PAN_DB_LO, "db_hi": PAN_DB_HI, "radio": str(radio or ""),
                          "spec": base64.b64encode(b.tobytes()).decode()}
        # the slot panels show all channels at once. They get a wide fixed range (finer steps than the main
        # panadapter) and choose their own automatic or hand-set scale in the browser.
        ball = np.clip((db - SLOT_DB_LO) * (255.0 / (SLOT_DB_HI - SLOT_DB_LO)), 0, 255).astype(np.uint8)
        fa = dict(PAN_FRAME["f"])
        fa["spec"] = base64.b64encode(ball.tobytes()).decode()
        fa["db_lo"], fa["db_hi"] = SLOT_DB_LO, SLOT_DB_HI
        fa["t"] = time.time()
        PAN_FRAME["all"][int(idx)] = fa


def publish_meter(level_db, tune_hz, bw_hz, idx, radio=""):
    with PAN_FRAME["lock"]:
        old = PAN_FRAME["all"].get(int(idx))
    if old and old.get("rate", 0) > 0 and time.time() - old.get("t", 0) < 5.0:
        return          # a real picture (a Flex) missed one round, e.g. right after a retune: keep it instead of flashing a flat line (0.6.0e)
    """A radio that only reports its own meter (a CAT radio) has no band picture: show a flat line at its level."""
    spec = np.full(64, 10.0 ** (float(level_db) / 10.0))
    publish_spectrum(tune_hz, 0, spec, tune_hz, bw_hz, level_db, idx, radio)


class Settings:
    """Thread-safe holder for the settings dictionary."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = json.loads(json.dumps(DEFAULT_SETTINGS))
        if os.path.exists(path):
            try:
                with open(path) as f:
                    self.data.update(json.load(f))
            except Exception as e:
                print(f"[settings] could not read {path}: {e} (using defaults)")

    def get(self):
        with self.lock:
            return json.loads(json.dumps(self.data))

    def update(self, new):
        with self.lock:
            self.data.update(new)
            try:
                with open(self.path, "w") as f:
                    json.dump(self.data, f, indent=2)
            except Exception as e:
                print(f"[settings] could not save {self.path}: {e}")


# ----------------------------------------------------------------------------
# GPS
# ----------------------------------------------------------------------------
class Fix:
    """One GPS position report."""

    def __init__(self, lat, lon, speed_mps, course_deg, t_rx, sats=None, hdop=None):
        self.lat, self.lon = lat, lon
        self.speed_mps = speed_mps
        self.course_deg = course_deg
        self.t_rx = t_rx          # time the Mac received it
        self.sats, self.hdop = sats, hdop


def nmea_checksum_ok(line):
    """NMEA lines look like  $GPRMC,....*5A   -  the part after * is a checksum."""
    if "*" not in line or not line.startswith("$"):
        return True  # be forgiving: some apps omit it
    body, _, cs = line[1:].partition("*")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(cs.strip()[:2], 16)
    except ValueError:
        return False


def nmea_to_degrees(value, hemi):
    """NMEA gives ddmm.mmmm - convert to plain decimal degrees."""
    if not value:
        return None
    dot = value.index(".")
    deg = float(value[: dot - 2])
    minutes = float(value[dot - 2:])
    d = deg + minutes / 60.0
    return -d if hemi in ("S", "W") else d


def gps_stale_message(age_s, interval_s):
    """3.0.0q: what to tell the person when no new position has come for a few seconds. If the app really only sends a position every
    N seconds (an app setting, or the phone being still), say so: that is not a dropout, and a drive needs about one a second."""
    if interval_s is not None and interval_s >= 4.0:
        return ("The GPS app only sends a new position about every %d seconds, so the position looks stopped in between (it stopped %d s ago). "
                "That is too slow for a drive. In the GPS app set its update rate (interval) to 1 second. Some apps also send more often once "
                "the phone is moving." % (round(interval_s), int(age_s)))
    return ("Connected to the GPS app, but its position stopped updating %d s ago. Check the phone: Location Services on, "
            "the app set to 'While Using' with Precise Location, and the app open on screen." % int(age_s))


def gps_nofix_message(spec):
    """3.0.0t: the GPS talks but says it has no position fix. A USB GPS has no phone and no app, so it gets its own words."""
    if str(spec).startswith("serial:"):
        return ("The USB GPS is connected and sending data, but it has no position fix yet (it cannot hear any satellites). "
                "Put it where it can see the sky: outside, or on a windowsill away from metal and walls. "
                "The first fix after it has been off can take 5 to 15 minutes.")
    return ("Connected to the GPS app, but the phone has no position fix. The satellite count shown is only what the app reports. "
            "Check Location Services on the phone and take it where it can see the sky.")


class NmeaGps(threading.Thread):
    """
    Background thread. Reads NMEA text lines from either
      - a TCP address   (iPhone running GPS2IP)      -> "tcp:192.168.1.5:11123"
      - a serial port   (USB GPS puck)               -> "serial:/dev/cu.usbmodem1101:9600"
    and keeps the newest position in self.fix.
    """

    def __init__(self, spec):
        super().__init__(daemon=True)
        self.spec = spec
        self.fix = None
        self.sats = None
        self.hdop = None
        self.status = "starting"
        self.lines = 0
        self.rmc_a = self.rmc_v = 0          # how many RMC sentences said "valid" / "no fix"
        self.upd = []                        # 3.0.0q: when the app delivered each new position (a set of sentences counts once)
        self._spd = 0.0                      # 3.0.0p: the newest speed (m/s) and course the app told us, from RMC or VTG
        self._crs = 0.0
        self.types = {}                      # sentence type -> count, to show what the GPS app really sends
        self.recent = []                     # the last few raw sentences, for the "what is arriving" display
        self.lock = threading.Lock()
        self._halt = threading.Event()
        self._sock = None

    def stop(self):
        """Stop listening and let go of the serial port / network connection."""
        self._halt.set()
        s = self._sock
        if s is not None:                    # close at once so a GPS app that serves one connection is free for the next one
            try:
                s.close()
            except Exception:
                pass

    # -- open the right kind of connection and yield text lines forever
    def _lines(self):
        kind, _, rest = self.spec.partition(":")
        if kind == "tcp":
            host, _, port = rest.rpartition(":")
            while not self._halt.is_set():
                s = None
                try:
                    self.status = f"connecting to {host}:{port}"
                    s = socket.create_connection((host, int(port)), timeout=10)
                    s.settimeout(5)
                    self._sock = s
                    self.status = f"connected {host}:{port}"
                    buf = b""
                    while not self._halt.is_set():
                        try:
                            chunk = s.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            raise ConnectionError("GPS app closed the connection")
                        buf += chunk
                        while b"\n" in buf:
                            line, _, buf = buf.partition(b"\n")
                            yield line.decode("ascii", "ignore").strip()
                except Exception as e:
                    self.status = f"GPS link lost ({e}); retrying"
                    time.sleep(2)
                finally:
                    try:
                        if s is not None:
                            s.close()
                    except Exception:
                        pass
        elif kind == "udp":
            # 3.0.0r: the GPS app sends its sentences to THIS computer (a "UDP client" in the app, pointed at this computer's address
            # and this port). We only listen.
            port = int(rest or 11123)
            while not self._halt.is_set():
                s = None
                try:
                    self.status = "listening for the GPS app on UDP port %d (nothing has arrived yet)" % port
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.bind(("", port))
                    s.settimeout(1.0)
                    self._sock = s
                    first = True
                    while not self._halt.is_set():
                        try:
                            data, addr = s.recvfrom(4096)
                        except socket.timeout:
                            continue
                        if first:
                            self.status = "receiving from %s on UDP port %d" % (addr[0], port)
                            first = False
                        for line in data.decode("ascii", "ignore").splitlines():
                            line = line.strip()
                            if line:
                                yield line
                except OSError as e:
                    if self._halt.is_set():
                        break
                    self.status = "cannot listen on UDP port %d (%s); is another program using it? Retrying" % (port, e)
                    time.sleep(2)
                finally:
                    try:
                        if s is not None:
                            s.close()
                    except Exception:
                        pass
        elif kind == "serial":
            port, _, baud = rest.partition(":")
            baud = int(baud) if baud else 9600
            try:
                import serial  # pip install pyserial
            except ImportError:
                self.status = "pyserial not installed (pip3 install pyserial)"
                print("ERROR:", self.status)
                return
            while not self._halt.is_set():
                try:
                    self.status = f"opening {port} @ {baud}"
                    with serial.Serial(port, baud, timeout=1) as ser:
                        self.status = f"connected {port}"
                        while not self._halt.is_set():
                            raw = ser.readline()
                            if raw:
                                yield raw.decode("ascii", "ignore").strip()
                except Exception as e:
                    self.status = f"serial error ({e}); retrying"
                    time.sleep(2)
        else:
            self.status = f"unknown GPS spec '{self.spec}'"

    def _position(self, lat, lon):
        """3.0.0p: a valid position from ANY sentence (RMC, GGA or GLL) is a position update. Some GPS apps (GPS Metrics) mix their
        sentences, and waiting for RMC alone made the position look stopped when only the other sentences were arriving."""
        if lat is None or lon is None:
            return False
        with self.lock:
            self.fix = Fix(lat, lon, self._spd, self._crs, time.time(), self.sats, self.hdop)
        self._note_update()
        self.status = "fix OK"
        return True

    def _note_update(self):
        """3.0.0q: remember when a NEW position arrived. The sentences of one set (RMC, GGA, GLL...) come together and count once."""
        t = time.time()
        if not self.upd or t - self.upd[-1] > 1.0:
            self.upd = (self.upd + [t])[-8:]

    def update_interval(self):
        """Seconds between the app's position updates (the middle of the last few), or None until three have arrived."""
        u = list(self.upd)
        if len(u) < 3:
            return None
        g = sorted(b - a for a, b in zip(u, u[1:]))
        return g[len(g) // 2]

    def run(self):
        for line in self._lines():
            if self._halt.is_set():
                break
            if not line.startswith("$") or not nmea_checksum_ok(line):
                continue
            self.lines += 1
            f = line.split("*")[0].split(",")
            kind = f[0][3:]  # "RMC", "GGA" ... (ignores GP/GN/GL prefix)
            self.types[kind] = self.types.get(kind, 0) + 1
            self.recent = (self.recent + [line[:90]])[-6:]
            if kind == "RMC" and len(f) > 2:
                if f[2] == "A":
                    self.rmc_a += 1
                else:
                    self.rmc_v += 1
            try:
                if kind == "GGA" and len(f) > 8:
                    self.sats = int(f[7]) if f[7] else None
                    self.hdop = float(f[8]) if f[8] else None
                    if len(f) > 6 and f[6] not in ("", "0"):
                        self._position(nmea_to_degrees(f[2], f[3]), nmea_to_degrees(f[4], f[5]))
                elif kind == "RMC" and len(f) > 8 and f[2] == "A":
                    lat = nmea_to_degrees(f[3], f[4])
                    lon = nmea_to_degrees(f[5], f[6])
                    spd = float(f[7]) * KNOTS_TO_MPS if f[7] else 0.0
                    if spd < 0:                      # iPhones say -1 when the speed is unknown: treat as standing still
                        spd = 0.0
                    crs = float(f[8]) if f[8] else 0.0
                    self._spd, self._crs = spd, crs
                    if lat is not None and lon is not None:
                        with self.lock:
                            self.fix = Fix(lat, lon, spd, crs, time.time(),
                                           self.sats, self.hdop)
                        self._note_update()
                        self.status = "fix OK"
                    else:
                        self.status = "the GPS app sends 'valid' sentences with no position in them (the phone has no location yet)"
                elif kind == "RMC" and len(f) > 2 and f[2] != "A":
                    self.status = "no GPS fix yet (move the antenna to open sky)"
                elif kind == "GLL" and len(f) > 6 and f[6] == "A":
                    self._position(nmea_to_degrees(f[1], f[2]), nmea_to_degrees(f[3], f[4]))
                elif kind == "VTG" and len(f) > 5:
                    if f[5]:
                        self._spd = max(0.0, float(f[5]) * KNOTS_TO_MPS)
                    if f[1]:
                        self._crs = float(f[1])
            except (ValueError, IndexError):
                pass

    def latest(self):
        with self.lock:
            return self.fix


# Demo route used by --gps sim: a loop around a few blocks (local x,y in meters).
SIM_ORIGIN = (39.7700, -86.1600)
SIM_ROUTE_M = [(0, 0), (900, 0), (900, 700), (200, 700), (200, 300), (-400, 300),
               (-400, -400), (500, -400), (500, 0)]
SIM_NOISE_SOURCE_M = (880, 420)   # pretend leaky power pole, east side of route


def m_to_latlon(x, y, origin=SIM_ORIGIN):
    lat = origin[0] + y / 111320.0
    lon = origin[1] + x / (111320.0 * math.cos(math.radians(origin[0])))
    return lat, lon


class SimGps:
    """Pretend GPS that drives the demo route at 40 mph, 10 position updates/second."""

    def __init__(self):
        self.t = 0.0
        self.dist = 0.0
        self.speed = 40.0 / MPH_PER_MPS
        self.stop = None                       # testing aid: NT_SIM_STOP="start_s:length_s" = a pretend red light
        try:
            a, b = os.environ.get("NT_SIM_STOP", "").split(":")
            self.stop = (float(a), float(b))
        except ValueError:
            pass
        segs, total = [], 0.0
        for a, b in zip(SIM_ROUTE_M[:-1], SIM_ROUTE_M[1:]):
            d = math.dist(a, b)
            segs.append((a, b, d, total))
            total += d
        self.segs, self.total = segs, total
        self.status = "simulated GPS"
        self.finished = False
        self.lines = 0

    def latest(self):
        self.t += 0.1
        moving = not (self.stop and self.stop[0] <= self.t < self.stop[0] + self.stop[1])
        if moving:
            self.dist += self.speed * 0.1
        dist = self.dist
        if dist >= self.total:
            self.finished = True
            dist = self.total - 0.01
        for a, b, d, start in self.segs:
            if dist <= start + d:
                f = (dist - start) / d
                x, y = a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])
                course = (math.degrees(math.atan2(b[0] - a[0], b[1] - a[1]))) % 360
                lat, lon = m_to_latlon(x, y)
                self.lines += 1
                return Fix(lat, lon, self.speed if moving else 0.0, course, time.time(), 12, 0.9)
        return None


# ----------------------------------------------------------------------------
# SDR
# ----------------------------------------------------------------------------
class SimSdr:
    """Pretend radio. Noise floor plus a 'noisy pole' that is stronger on low bands."""
    name = "simulated SDR"

    def __init__(self):
        self.rng = np.random.default_rng(1)
        if os.environ.get("NT_SIM_SINGLE"):       # testing aid: behave like a one-tuner radio (frequencies take turns)
            self.multi = False

    def measure(self, freq_hz, bw_hz, lat, lon, settings):
        sx, sy = SIM_NOISE_SOURCE_M
        px = (lon - SIM_ORIGIN[1]) * 111320.0 * math.cos(math.radians(SIM_ORIGIN[0]))
        py = (lat - SIM_ORIGIN[0]) * 111320.0
        d = max(math.hypot(px - sx, py - sy), 5.0)
        mhz = freq_hz / 1e6
        strength = 45.0 if mhz < 10 else 30.0           # low bands carry farther
        reach = 250.0 if mhz < 10 else 80.0             # VHF is more local
        floor = -92.0 if mhz < 10 else -100.0
        level = floor + strength * math.exp(-d / reach) + self.rng.normal(0, 1.2)
        self._last = self._make_spec(freq_hz, bw_hz, level)
        return float(level)

    def _make_spec(self, freq_hz, bw_hz, level):
        n, rate = 4096, 2_000_000
        lo = freq_hz - 200_000
        hz = (np.arange(n) / n - 0.5) * rate + lo
        floor = 10 ** (-10.4) * (1 + 0.35 * self.rng.standard_normal(n)).clip(0.2, None)
        hump = 10 ** (level / 10.0) / max(bw_hz / (rate / n), 1) * np.exp(-0.5 * ((hz - freq_hz) / max(bw_hz, 3000.0)) ** 2)
        carriers = np.zeros(n)
        for off, amp in ((-450_000, 3e-9), (350_000, 1.2e-9), (120_000, 6e-10)):
            carriers[int((off + 200_000 + rate / 2) / rate * n) % n] += amp * 1e1
        return lo, rate, floor + hump + carriers, level

    def spectrum(self, freq_hz, bw_hz, lat, lon, settings):
        level = self.measure(freq_hz, bw_hz, lat, lon, settings)
        return self._last

    def last_frame(self):
        return getattr(self, "_last", None)

    # The practice radio also reports every channel together, so the "slices" view can be tried without hardware.
    multi = True
    pos = (0.0, 0.0)

    def measure_all(self, chans, settings):
        out = []
        for ch in chans[:MAX_CHANNELS]:
            lv = self.measure(ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, self.pos[0], self.pos[1], settings)
            out.append((lv, time.time(), self._last))
        return out


class SoapySdr:
    """Real SDRplay through the SoapySDR library."""

    OFFSET_HZ = 200_000     # tune this far below the target to dodge the DC spike
    SAMPLE_RATE = 2_000_000
    NSAMP = 32768           # samples per measurement (about 16 ms)
    SETTLE = 8192           # fresh samples thrown away after a retune (about 4 ms)
    SETTLE_LONG = 65536     # used when jumping DOWN from a much stronger frequency (about 33 ms)
    JUMP_DB = 10.0          # a drop of more than this many dB counts as 'much stronger before'
    DRAIN = True            # first empty out old samples still queued from the previous frequency
    FFT_N = 4096

    def __init__(self, settings):
        SoapySDR, note = C.find_soapy()
        if SoapySDR is None:
            L.error("radio library (SoapySDR) not available: %s" % note)
            sys.exit(
                "\nERROR: the radio library (SoapySDR) is not available.\n"
                f"       {note}\n"
                "       In the RFI Trail window, press 'Health check' for plain-English help,\n"
                "       or tick 'Practice mode' to try everything without the radio.\n")
        from SoapySDR import SOAPY_SDR_RX, SOAPY_SDR_CF32
        self.S = SoapySDR
        self.RX, self.CF32 = SOAPY_SDR_RX, SOAPY_SDR_CF32
        self._open_device(SoapySDR)
        d = self.dev
        d.setSampleRate(self.RX, 0, self.SAMPLE_RATE)
        try:
            d.setBandwidth(self.RX, 0, self.BANDWIDTH)
        except Exception:
            pass
        # Turn the automatic gain OFF so readings are comparable along the route
        try:
            d.setGainMode(self.RX, 0, False)
        except Exception:
            pass
        self.apply_gain(settings)
        self.stream = d.setupStream(self.RX, self.CF32)
        d.activateStream(self.stream)
        self.buf = np.zeros(self.NSAMP, np.complex64)
        self.scratch = np.zeros(65536, np.complex64)
        self._levels, self._prev_level, self._prev_freq = {}, None, None
        self.window = np.hanning(self.FFT_N).astype(np.float32)
        self.win_pow = float(np.sum(self.window ** 2))

    BANDWIDTH = 1_536_000

    def _open_device(self, SoapySDR):
        devs = SoapySDR.Device.enumerate("driver=sdrplay")
        if not devs:
            L.error("no SDRplay found by SoapySDR (radio unplugged, SDRplay API service not running, or another program is using it)")
            sys.exit("\nERROR: no SDRplay found. Is it plugged in, and is the SDRplay "
                     "API service installed and running? (see README step 2)\n")
        self.dev = SoapySDR.Device(devs[0])
        _d = dict(devs[0])
        self.name = "SDRplay " + str(_d.get("label", _d.get("serial", "")))

    def _tune(self, lo, freq_hz):
        self.dev.setFrequency(self.RX, 0, lo)

    def apply_gain(self, settings):
        key = (settings["if_gain_db"], settings["rf_gain_state"])
        if key == getattr(self, "_gain_key", None):
            return
        for name, val in (("IFGR", settings["if_gain_db"]), ("RFGR", settings["rf_gain_state"])):
            try:
                self.dev.setGain(self.RX, 0, name, float(val))
            except Exception:
                pass
        self._gain_key = key

    def _read(self, n):
        got = 0
        while got < n:
            sr = self.dev.readStream(self.stream, [self.buf[got:]], n - got, timeoutUs=500_000)
            if sr.ret > 0:
                got += sr.ret
            elif sr.ret < 0:
                return False
        return True

    def _skip(self, n):
        """Read and throw away n samples (in pieces that fit the scratch buffer)."""
        left = n
        while left > 0:
            sr = self.dev.readStream(self.stream, [self.scratch], min(left, self.scratch.size), timeoutUs=500_000)
            if sr.ret > 0:
                left -= sr.ret
            elif sr.ret < 0:
                return False
        return True

    def _drain(self, max_s=0.15):
        """Throw away everything queued from before the retune. After a long pause the backlog is deep
        and arrives in bursts, so one empty poll does not mean the queue is empty: only stop after it
        has stayed empty for a few polls in a row (or the time budget runs out)."""
        t_end = time.time() + max_s
        empties = 0
        try:
            while time.time() < t_end:
                sr = self.dev.readStream(self.stream, [self.scratch], self.scratch.size, timeoutUs=0)
                if sr.ret > 0:
                    empties = 0
                    continue
                empties += 1
                if empties >= 3:
                    break
                time.sleep(0.001)
        except Exception:
            pass

    def measure(self, freq_hz, bw_hz, lat, lon, settings):
        known = self._levels.get(freq_hz)
        level, used_long = self._measure_once(freq_hz, bw_hz, settings, False)
        # Safety net: a quick reading that disagrees strongly with this frequency's last known level,
        # in EITHER direction, may be stale data from the previous frequency (seen on real hardware).
        # Re-read once with the long wait and believe that one. A real change (a noise source!) simply
        # costs one long reading and is kept.
        if (not used_long and known is not None and level == level
                and abs(level - known) > self.JUMP_DB):
            level, used_long = self._measure_once(freq_hz, bw_hz, settings, True)
        self._levels[freq_hz] = level
        return level

    def _measure_once(self, freq_hz, bw_hz, settings, force_long):
        self.apply_gain(settings)
        offset = min(self.OFFSET_HZ, max(freq_hz - 1_000, 0))
        lo = freq_hz - offset
        self._tune(lo, freq_hz)
        # The radio keeps streaming while we wait between dots, so its queue can still hold samples
        # taken on the PREVIOUS frequency. Empty that queue, then throw away a short stretch of fresh
        # samples (the retune glitch) before measuring.
        if self.DRAIN:
            self._drain()
        # Test results on real hardware: a strong signal's leftovers swamp a quiet reading unless
        # about 65,000 fresh samples are thrown away. That costs ~33 ms, so only do it when the
        # previous reading was much stronger than this frequency's last known level (or unknown).
        known = self._levels.get(freq_hz)
        prev = self._prev_level
        long_wait = force_long or (prev is not None and (known is None or prev - known > self.JUMP_DB)
                     and self._prev_freq != freq_hz)
        self._skip(self.SETTLE_LONG if long_wait else self.SETTLE)
        if not self._read(self.NSAMP):
            return float("nan"), long_wait
        x = self.buf
        nseg = self.NSAMP // self.FFT_N
        segs = x[: nseg * self.FFT_N].reshape(nseg, self.FFT_N) * self.window
        spec = np.abs(np.fft.fftshift(np.fft.fft(segs, axis=1), axes=1)) ** 2
        spec = spec.mean(axis=0) / (self.FFT_N * self.win_pow)   # power per bin, full-scale = 1
        binw = self.SAMPLE_RATE / self.FFT_N
        centre = self.FFT_N // 2 + int(round(offset / binw))
        half = max(int(round(bw_hz / binw / 2)), 1)
        band = spec[centre - half: centre + half + 1]
        level = 10.0 * math.log10(float(band.sum()) + 1e-20)    # dBFS
        self._last = (lo, self.SAMPLE_RATE, spec, level)
        self._prev_level, self._prev_freq = level, freq_hz
        return level, long_wait

    def last_frame(self):
        return getattr(self, "_last", None)

    def spectrum(self, freq_hz, bw_hz, lat, lon, settings):
        """A fresh capture used to keep the live picture moving between dots."""
        self.measure(freq_hz, bw_hz, lat, lon, settings)
        return self._last

    def close(self):
        try:
            self.dev.deactivateStream(self.stream)
            self.dev.closeStream(self.stream)
        except Exception:
            pass


class RemoteRadio:
    """3.0.0d: a radio the control panel's live view already owns. The logger never opens it: it asks the panel for each channel's level,
    and the panel reads it from the samples the live view is hearing anyway (a channel inside the picture needs no retune at all)."""
    multi = False

    def __init__(self, rid, name):
        self.rid, self.name = rid, name
        self.url = os.environ.get("NT_PANEL", "").rstrip("/")
        self._last, self.last_error = None, ""
        self.retunes = 0

    def apply_gain(self, settings):
        pass

    def measure(self, freq_hz, bw_hz, lat, lon, settings):
        import base64, json, urllib.request
        body = json.dumps({"radio": self.rid, "freq_hz": freq_hz, "bw_hz": bw_hz}).encode()
        try:
            req = urllib.request.Request(self.url + "/api/radio/measure", data=body, method="POST",
                                         headers={"X-NT": "1", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as r:
                j = json.loads(r.read())
        except Exception as e:
            try:
                err = json.loads(e.read()).get("error") if hasattr(e, "read") else None
            except Exception:
                err = None
            self.last_error = str(err or e)
            return float("nan")
        self.last_error = ""
        spec = np.frombuffer(base64.b64decode(j["spec"]), np.float32)
        if j.get("retuned"):
            self.retunes += 1
        self._last = (float(j["lo"]), int(j["rate"]), spec, float(j["level"]))
        return float(j["level"])

    def last_frame(self):
        return self._last

    def spectrum(self, freq_hz, bw_hz, lat, lon, settings):
        self.measure(freq_hz, bw_hz, lat, lon, settings)
        return self._last

    def close(self):
        pass


class RemoteMulti:
    """3.0.0f: the Hermes Lite 2, the ANAN and the CAT radios are owned by the control panel's live view (the slices preview). The logger
    never opens them: it takes each channel's newest reading from the panel, so Start logging does not restart these radios."""
    multi = True

    def __init__(self, rid, name):
        self.rid, self.name = rid, name
        self.url = os.environ.get("NT_PANEL", "").rstrip("/")
        self._health, self.last_error = {}, ""

    def apply_gain(self, settings):
        pass

    def measure_all(self, chans, settings):
        import base64, json, urllib.request
        nan = (float("nan"), time.time(), None)
        body = json.dumps({"radio": self.rid, "channels": [{"mhz": c["mhz"], "bw_khz": c["bw_khz"]} for c in chans]}).encode()
        try:
            req = urllib.request.Request(self.url + "/api/slices/latest", data=body, method="POST",
                                         headers={"X-NT": "1", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                j = json.loads(r.read())
        except Exception as e:
            self.last_error = str(e)
            return [nan] * len(chans)
        self.last_error = j.get("note", "")
        self._health = j.get("health") or {}
        out = []
        for it in j.get("results", []):
            fr = None
            if it.get("spec"):
                fr = (float(it["lo"]), int(it["rate"]), np.frombuffer(base64.b64decode(it["spec"]), np.float32), float(it["level"]))
            out.append((float(it["level"]), float(it["t"]), fr))
        return out or [nan] * len(chans)

    def health(self):
        return dict(self._health)

    def slot_notes(self, chans):
        return {}

    def close(self):
        pass


def panel_owns_radios():
    return bool(os.environ.get("NT_PANEL"))


def panel_owns(rid):
    """Is this radio kept open by the control panel (so the logger reads it from there)?"""
    return panel_owns_radios() and str(rid) in os.environ.get("NT_PANEL_RADIOS", "").split(",")


RTL_IDS = C.RTL_IDS
RTL_DIRECT_BELOW_HZ = 24_000_000                # an RTL-SDR Blog V3 hears HF only through "direct sampling"


def is_rtl(name):
    return str(name or "") in RTL_IDS


def rtl_list():
    """The RTL-SDR dongles, in a steady order (sorted by serial number, then by true position), as a list of dicts: serial, label, pos, held.
    The driver leaves out a dongle that is open, so the dongles held open (by this program or by one of its radio helpers) are added back.
    'pos' is the dongle's true position among all of them; it is what tells two dongles with the SAME serial number apart (3.0.0l).
    Returns (list, note)."""
    SoapySDR, note = C.find_soapy()
    if SoapySDR is None:
        return [], "The radio library (SoapySDR) is not available. " + str(note)
    try:
        devs = [dict(d) for d in SoapySDR.Device.enumerate("driver=rtlsdr")]
    except Exception as e:
        return [], "Looking for RTL-SDR dongles failed: %s" % e
    free = [{"serial": str(d.get("serial", "")), "label": str(d.get("label", "RTL-SDR")), "held": False} for d in devs]
    held = []
    for h in C.rtl_held():
        ser = h["serial"]
        same = sum(1 for f in free if f["serial"] == ser)
        if ser and same == 1 and sum(1 for x in C.rtl_held() if x["serial"] == ser) == 1 and h.get("pos") is None:
            continue                                          # a driver that still lists the open dongle, unique serial: already there
        held.append({"serial": ser, "label": h["label"], "pos": h.get("pos"), "held": True, "mine": bool(h.get("mine"))})
    total = len(free) + len(held)
    taken = {h["pos"] for h in held if h["pos"] is not None}
    spare = [i for i in range(total) if i not in taken]             # the positions the free dongles stand on, in the order the driver gave them
    for h in held:
        if h["pos"] is None and spare:
            h["pos"] = spare.pop(0)                               # (position unknown: take the first free one)
    for f in free:
        f["pos"] = spare.pop(0) if spare else total
    out = free + held
    out.sort(key=lambda d: (d["serial"], d["pos"]))
    if not out:
        return out, "No RTL-SDR dongle found. " + C.why_radio_missing("rtl")
    return out, ""


class RtlSdr(SoapySdr):
    """An RTL-SDR dongle (for example the RTL-SDR Blog V3) through SoapySDR. One dongle = one receiver, so
    its slots take turns, exactly like the SDRplay; but each dongle runs on its own, so several dongles
    read at the same time. NOT YET TRIED ON REAL DONGLES (version 1.4.0)."""

    SAMPLE_RATE = 2_048_000
    BANDWIDTH = 1_800_000
    OFFSET_HZ = 200_000

    def __init__(self, settings, slot_id="rtl1"):
        self.slot_id = slot_id
        self.index = RTL_IDS.index(slot_id)
        self._direct = None
        SoapySdr.__init__(self, settings)

    def _open_device(self, SoapySDR):
        devs, note = rtl_list()
        for _ in range(10):                      # 3.0.0b: a dongle the live view has only just let go can take a few seconds to show up again
            if devs:
                break
            time.sleep(1.0)
            devs, note = rtl_list()
        if not devs:
            L.error("no RTL-SDR dongle found by SoapySDR: " + note)
            raise RuntimeError("No RTL-SDR dongle was found. Is it plugged in, and are its drivers installed "
                               "(Windows: the Zadig step in the guide)? " + note)
        if self.index >= len(devs):
            raise RuntimeError("Radio chooser says RTL-SDR %d, but only %d dongle%s found." %
                               (self.index + 1, len(devs), "" if len(devs) == 1 else "s are"))
        pick = devs[self.index]
        if pick.get("held") and not pick.get("mine"):
            raise RuntimeError("RTL-SDR %d is already open in another slot or program." % (self.index + 1))
        unique = bool(pick["serial"]) and sum(1 for d in devs if d["serial"] == pick["serial"]) == 1
        # a unique serial number keeps the same dongle in the same slot after a replug; shared serials fall back to position
        args = {"driver": "rtlsdr", "serial": pick["serial"]} if unique else {"driver": "rtlsdr", "rtl": str(pick["pos"])}
        self.dev = C.rtl_device(SoapySDR, args, pos=pick["pos"])
        self.name = "RTL-SDR %d (%s)" % (self.index + 1, pick["serial"] or pick["label"])

    def apply_gain(self, settings):
        g = settings.get("rtl_gain_db") or {}
        v = g.get(self.slot_id, 30) if isinstance(g, dict) else 30
        key = ("rtl", v)
        if key == getattr(self, "_gain_key", None):
            return
        try:
            self.dev.setGain(self.RX, 0, float(v))             # the tuner gain, 0 to about 49 dB; the dongle's own automatic gain stays OFF
        except Exception:
            pass
        self._gain_key = key

    def _tune(self, lo, freq_hz):
        want = 2 if freq_hz < RTL_DIRECT_BELOW_HZ else 0       # HF: the dongle's Q-branch direct sampling (V3 and similar)
        if want != self._direct:
            try:
                self.dev.writeSetting("direct_samp", str(want))
            except Exception:
                pass
            self._direct = want
        if lo != getattr(self, "_lo", None):                   # one slot on this dongle: do not re-program the tuner every picture (keeps it streaming like a real panadapter)
            self.dev.setFrequency(self.RX, 0, lo)
            self._lo = lo


KNOWN_HL2 = None          # (ip, receivers) when the control panel hands over a radio it already found


class HermesLite2:
    """Hermes Lite 2 over the network (see hl2.py). Its receivers run at the same time, each on its own
    frequency, so all channels are read at the SAME instant with no retuning in between."""

    FFT_N = 4096
    name = "Hermes Lite 2"
    multi = True                      # every channel is measured together

    def __init__(self, settings, ip="", rate=96000, port=1024):
        import hl2
        self.hl2 = hl2
        self._ip_cfg = ip
        self._rc_t = 0.0                           # 3.0.0u: when the last reconnect attempt was
        self.reconnects = 0
        found = []
        if KNOWN_HL2:                              # the control panel already found this radio: no need to ask again
            found = [{"ip": KNOWN_HL2[0], "port": port, "nrx": KNOWN_HL2[1]}]
        for _try in range(0 if found else 3):                      # a Hermes that was just released can take a few seconds to answer again
            hl2.OTHER_RADIOS.clear()
            found = hl2.discover(ip or None, timeout=3.0, port=port)
            if not found and ip:                   # 3.0.0u: the saved address may be old (the radio can get a new one after a power cycle): search the whole network
                found = hl2.discover(None, timeout=3.0, port=port)
            if found:
                break
        if not found:
            L.error("no Hermes Lite 2 found (ip=%r)" % ip)
            if hl2.OTHER_RADIOS:
                raise RuntimeError("A radio at %s answered, but it is not a Hermes Lite 2 (it looks like an ANAN). Set this slot's Radio to ANAN." % next(iter(hl2.OTHER_RADIOS)))
            raise RuntimeError("No Hermes Lite 2 answered. Check the network cable and the radio's power, that nothing "
                               "else (Thetis, SDR Console) is using the radio, and the address on the control panel.")
        d = found[0]
        self.info = d
        self.rate = int(rate)
        self.nrx = max(1, min(MAX_CHANNELS, d["nrx"]))
        self.name = "Hermes Lite 2 (%s)" % d["ip"]
        self.client = hl2.Hl2Client(d["ip"], d["port"], rate=self.rate, nrx=self.nrx)
        self.client.lna_db = settings.get("hl2_gain_db", 15)
        chans = settings.get("channels") or []
        for i in range(self.nrx):
            mhz = chans[i]["mhz"] if i < len(chans) else (chans[0]["mhz"] if chans else 7.0)
            self.client.freq[i] = int(float(mhz) * 1e6)
        try:
            self.client.start()
        except hl2.Hl2Error as e:
            L.error(str(e))
            raise RuntimeError(str(e))
        self.window = np.hanning(self.FFT_N).astype(np.float32)
        self.win_pow = float(np.sum(self.window ** 2))
        self.nseg = max(1, int(round(0.064 * self.rate / self.FFT_N)))     # about 64 ms of data per reading
        self._gain = self.client.lna_db
        self.frames = {}

    def apply_gain(self, settings):
        g = settings.get("hl2_gain_db", 15)
        if g != self._gain:
            self.client.set_gain(g)
            self._gain = g

    def _level(self, x, bw_hz, shift_hz=0.0):
        n = self.FFT_N
        nseg = len(x) // n
        segs = x[: nseg * n].reshape(nseg, n) * self.window
        spec = np.abs(np.fft.fftshift(np.fft.fft(segs, axis=1), axes=1)) ** 2
        spec = spec.mean(axis=0) / (n * self.win_pow)
        binw = self.rate / n
        half = max(int(round(min(bw_hz, self.rate * 0.9) / binw / 2)), 1)
        c = n // 2 + int(round(shift_hz / binw))                 # the band may sit beside the tuned frequency (LSB / USB)
        lo_i, hi_i = max(0, c - half), min(n, c + half + 1)
        level = 10.0 * math.log10(float(spec[lo_i:hi_i].sum()) + 1e-20)
        return spec, level

    def _watchdog(self):
        """3.0.0u: the radio lost power or the cable was pulled (no samples for 4 s): start it again by itself, at its old
        or a new address, instead of waiting for the person to press Find radios."""
        c = self.client
        if not hasattr(self, "_ip_cfg") or c is None:
            return
        now = time.time()
        newest = max(list(c.t_last) + [getattr(c, "t_start", 0.0)])
        if newest and now - newest < 4.0:
            return
        if now - self._rc_t < 6.0:
            return
        self._rc_t = now
        L.warn("the Hermes Lite 2 stopped sending samples: looking for it again")
        freqs, gain, port = list(c.freq), c.lna_db, c.port
        try:
            c.stop()
        except Exception:
            pass
        found = []
        try:
            found = self.hl2.discover(c.ip, timeout=2.5, port=port) or self.hl2.discover(self._ip_cfg or None, timeout=2.5, port=port) \
                or self.hl2.discover(None, timeout=2.5, port=port)
        except Exception:
            found = []
        ip = found[0]["ip"] if found else c.ip
        new = self.hl2.Hl2Client(ip, port, rate=self.rate, nrx=self.nrx)
        new.lna_db = gain
        new.freq = freqs
        try:
            new.start()
        except self.hl2.Hl2Error as e:
            L.warn("the Hermes Lite 2 did not answer yet (%s)" % e)
            self.client = new
            return
        self.client = new
        self.name = "Hermes Lite 2 (%s)" % ip
        self.reconnects += 1
        self._ov_t = 0.0
        L.info("the Hermes Lite 2 is back (%s)" % ip)

    def measure_all(self, chans, settings):
        """One reading for every channel. Returns a list of (level_dbfs, time_of_reading, frame) per channel,
        frame = (centre_hz, rate, spectrum, level)."""
        self._watchdog()
        self.apply_gain(settings)
        out = []
        for i, ch in enumerate(chans[:MAX_CHANNELS]):
            rx = i % self.nrx
            hz = float(ch["mhz"]) * 1e6
            self.client.set_freq(rx, hz)
        for i, ch in enumerate(chans[:MAX_CHANNELS]):
            rx = i % self.nrx
            hz = float(ch["mhz"]) * 1e6
            if i >= self.nrx:                                  # fewer receivers than channels: share one
                self.client.set_freq(rx, hz)
            try:
                x, t_mid = self.client.take(rx, self.nseg * self.FFT_N)
            except self.hl2.Hl2Error:
                out.append((float("nan"), time.time(), None))
                continue
            spec, level = self._level(x, float(ch["bw_khz"]) * 1e3, band_shift_hz(ch))
            fr = (hz, self.rate, spec, level)
            self.frames[i] = fr
            out.append((level, t_mid, fr))
        return out

    # single-channel interface, used by the self-tests
    def measure(self, freq_hz, bw_hz, lat, lon, settings):
        r = self.measure_all([{"mhz": freq_hz / 1e6, "bw_khz": bw_hz / 1e3}], settings)[0]
        return r[0]

    def last_frame(self):
        return self.frames.get(0)

    def spectrum(self, freq_hz, bw_hz, lat, lon, settings):
        self.measure(freq_hz, bw_hz, lat, lon, settings)
        return self.frames[0]

    def health(self):
        c = self.client
        ov = c.overload
        c.overload = False
        now = time.time()
        if ov:                                   # keep the warning up for 10 s so it can be seen (the radio's flag is brief)
            self._ov_t = now
            self._ov_n = getattr(self, "_ov_n", 0) + 1
        recent = (now - getattr(self, "_ov_t", 0.0)) < 10.0
        hist = getattr(self, "_lh", None)
        if hist is None:
            hist = self._lh = []
        hist.append((now, int(c.lost), int(c.packets)))              # losses in the last 15 s say more than the whole-session total
        while len(hist) > 2 and now - hist[0][0] > 15.0:
            hist.pop(0)
        try:
            rl, rp = int(c.lost) - hist[0][1], int(c.packets) - hist[0][2]
            if rl > 0 and rp > 0 and rl > 0.005 * rp:
                import hl2_audio as _HA
                _HA._note("netloss", "radio network: %d of %d packets lost in the last 15 s (%.1f%%). Gaps in the sound can come from this: "
                                     "use a direct network cable and close other network-heavy programs." % (rl, rp, 100.0 * rl / rp))
        except Exception:
            pass
        return {"overload": bool(recent), "overload_count": int(getattr(self, "_ov_n", 0)),
                "lost_packets": int(c.lost), "packets": int(c.packets), "rate": self.rate, "receivers": self.nrx,
                "recent_lost": int(c.lost) - hist[0][1], "recent_packets": int(c.packets) - hist[0][2]}

    def close(self):
        try:
            self.client.stop()
        except Exception:
            pass


class AnanRadio(HermesLite2):
    """ANAN (OpenHPSDR Protocol 2) over the network, see anan.py. Like the Hermes Lite 2, its receivers run at the
    same time, each on its own frequency, so all channels are read at the SAME instant. Levels are in dBFS
    (not yet calibrated to dBm)."""

    name = "ANAN"

    def __init__(self, settings, ip="", rate=192000):
        import anan
        self.anan = anan
        self.hl2 = anan                                    # HermesLite2.measure_all catches self.hl2.Hl2Error: give it the same name
        ip = ip or os.environ.get("NT_ANAN_IP", "")
        found = []
        for _try in range(3):
            found = anan.discover(ip or None, timeout=3.0)
            if found:
                break
        if not found:
            L.error("no ANAN found (ip=%r)" % ip)
            raise RuntimeError("No ANAN answered. Check the network cable and the radio's power, and that nothing else "
                               "(Thetis, SDR Console) is using the radio.")
        d = found[0]
        if d.get("busy"):
            raise RuntimeError("The ANAN at %s is being used by another program (Thetis?). Close it and try again." % d["ip"])
        self.info = {"ip": d["ip"], "nrx": 4}
        self.rate = int(rate)
        self.nrx = 4
        self.name = "ANAN (%s)" % d["ip"]
        self.client = anan.AnanClient(d["ip"], anan.PORT, rate=self.rate, nrx=self.nrx)
        chans = settings.get("channels") or []
        for i in range(self.nrx):
            mhz = chans[i]["mhz"] if i < len(chans) else (chans[0]["mhz"] if chans else 7.0)
            self.client.freq[i] = int(float(mhz) * 1e6)
        try:
            self.client.start()
        except anan.AnanError as e:
            L.error(str(e))
            raise RuntimeError(str(e))
        self.window = np.hanning(self.FFT_N).astype(np.float32)
        self.win_pow = float(np.sum(self.window ** 2))
        self.nseg = max(1, int(round(0.064 * self.rate / self.FFT_N)))
        self._gain = 0
        self.frames = {}

    def apply_gain(self, settings):
        pass                                              # the ANAN's attenuator / preamp come with the calibration step


# Radio types known to this program. Adding a third radio later = one new class with the same
# functions (measure or measure_all, last_frame, close) and one line here.
RADIO_TYPES = {
    "sdrplay": "SDRplay (USB, one receiver - frequencies take turns)",
    "hl2": "Hermes Lite 2 (network, several receivers at once)",
    "anan": "ANAN (network, several receivers at once)",
}


class MultiRadio:
    """Several radios working together. Each frequency slot carries a "radio" name saying which
    radio measures it, so for example the Hermes Lite 2 can hold two HF slots while the SDRplay
    does an airband and a 70 cm slot. Every radio is opened once and used for all its slots."""

    multi = True

    def __init__(self, settings, hl2_ip="", hl2_rate=96000, hl2_port=1024, tolerant=False):
        chans = [c for c in settings.get("channels", []) if str(c.get("mhz", "")).strip() != ""]
        names = [str(c.get("radio") or "sdrplay") for c in chans if not c.get("skip")]
        self.radios = {}
        self.failed = {}                      # tolerant (live view only): radio id -> why it could not be opened; the other radios still run

        def open_one(rid, make):
            try:
                self.radios[rid] = make()
            except (Exception, SystemExit) as e:
                if not tolerant:
                    raise
                self.failed[rid] = (str(e).strip() if not isinstance(e, SystemExit) else "") or "The radio could not be opened."
        try:
            import radio_plugins
            ctx = {"hl2_ip": hl2_ip, "hl2_rate": hl2_rate, "hl2_port": hl2_port}
            for rid in sorted(set(names), key=lambda r: (str(r) != "hl2", str(r))):      # the Hermes first, as before
                drv = radio_plugins.driver_for_slot_value(rid)
                if drv is None or drv.planned:
                    open_one(rid, lambda rid=rid: (_ for _ in ()).throw(RuntimeError("Radio type '%s' is not available." % rid)))
                    continue
                own = [c for c in chans if (c.get("radio") or "sdrplay") == rid]
                open_one(rid, lambda drv=drv, rid=rid, own=own: drv.open(rid, settings, own, ctx))
        except BaseException:
            self.close()                      # one radio opened but the other failed: let the first go again
            raise
        keep_trying = bool(tolerant and any(r in self.NET_RADIOS for r in self.failed))      # 3.0.0u: a live view whose only radio is a network radio that is off keeps trying
        if not self.radios and not keep_trying:
            if self.failed:
                raise RuntimeError(next(iter(self.failed.values())))
            raise RuntimeError("No radio is assigned to any frequency.")
        self.name = " + ".join(self.radios[k].name for k in sorted(self.radios))
        self.frames = {}
        self.pos = (0.0, 0.0)
        self._ctx = {"hl2_ip": hl2_ip, "hl2_rate": hl2_rate, "hl2_port": hl2_port}

    NET_RADIOS = ("hl2", "anan")

    def retry_failed(self, settings):
        """3.0.0u: try again to open a network radio (Hermes, ANAN) that was not there when the program started
        (still booting, or powered off). True when one opened."""
        import radio_plugins
        changed = False
        for rid in list(self.failed):
            if rid not in self.NET_RADIOS:
                continue
            drv = radio_plugins.driver_for_slot_value(rid)
            own = [c for c in settings.get("channels", []) if (c.get("radio") or "sdrplay") == rid and not c.get("skip")
                   and str(c.get("mhz", "")).strip() != ""]
            if drv is None or drv.planned or not own:
                continue
            try:
                self.radios[rid] = drv.open(rid, settings, own, self._ctx)
            except (Exception, SystemExit) as e:
                self.failed[rid] = (str(e).strip() if not isinstance(e, SystemExit) else "") or self.failed[rid]
                continue
            self.failed.pop(rid, None)
            changed = True
            L.info("radio %s is now available" % rid)
        if changed:
            self.name = " + ".join(self.radios[k].name for k in sorted(self.radios))
        return changed

    def measure_all(self, chans, settings):
        """One reading per channel, each from its own radio. The Hermes Lite 2 slots are all read
        at the same instant; the SDRplay slots take turns on its single receiver."""
        out = [None] * len(chans)
        for rid, net in list(self.radios.items()):       # radios that read all their slots at the same instant (Hermes, ANAN)
            if not getattr(net, "multi", False):
                continue
            idx = [i for i, c in enumerate(chans) if (c.get("radio") or "sdrplay") == rid]
            if idx:
                try:
                    res = net.measure_all([chans[i] for i in idx], settings)
                except Exception:
                    res = [(float("nan"), time.time(), None)] * len(idx)
                for k, i in enumerate(idx):
                    out[i] = res[k]
                    if res[k][2]:
                        self.frames[i] = res[k][2]
        # every other radio (the SDRplay and each RTL-SDR dongle) has one receiver, so its own slots take turns;
        # different radios run side by side, each in its own thread, so dongles read at the same time
        groups = {}
        for i, c in enumerate(chans):
            rn = c.get("radio") or "sdrplay"
            if getattr(self.radios.get(rn), "multi", False) or c.get("skip") or rn not in self.radios:
                continue
            groups.setdefault(rn, []).append(i)

        def run_group(rn, idxs):
            r = self.radios[rn]
            for i in idxs:
                c = chans[i]
                try:
                    r.cur = c.get("slot", i)       # which slot this is (a Flex in Control mode keeps one slice and panadapter per slot)
                    r.want_mode = str(c.get("mode") or "AM").upper()       # and what the slot asks of the radio (0.5.0)
                    r.want_filt = int(c.get("filt_hz") or 0)
                    r.want_span = float(c.get("span_khz") or 0)
                    r.want_follow = bool(c.get("pan_follow"))
                    r.want_ctr = int(c.get("pan_ctr") or 0)
                except Exception:
                    pass
                try:
                    lv = r.measure(c["mhz"] * 1e6 + band_shift_hz(c), c["bw_khz"] * 1e3, self.pos[0], self.pos[1], settings)
                    fr = r.last_frame()
                except Exception:
                    lv, fr = float("nan"), None
                out[i] = (lv, time.time(), fr)
                if fr:
                    self.frames[i] = fr
        if len(groups) <= 1:
            for rn, idxs in groups.items():
                run_group(rn, idxs)
        else:
            ths = [threading.Thread(target=run_group, args=(rn, idxs), daemon=True) for rn, idxs in groups.items()]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=10)
        for rn, r in list(self.radios.items()):            # 3.0.0y: slots that were switched off hand their Flex slice back
            if hasattr(r, "release_idle"):
                try:
                    r.release_idle({chans[i].get("slot", i) for i in groups.get(rn, [])})
                except Exception:
                    pass
        for i in range(len(chans)):
            if out[i] is None:
                out[i] = (float("nan"), time.time(), None)
        return out

    def slot_notes(self, chans):
        """Why a slot gives no reading right now (a CAT radio that is on another frequency, or does not answer)."""
        out = {}
        for c in chans:
            r = self.radios.get(c.get("radio") or "sdrplay")
            note = getattr(r, "last_error", "") if r is not None else ""
            if note and c.get("slot"):
                out[c["slot"]] = note
        return out

    def health(self):
        h = {"radios": sorted(self.radios)}
        if "hl2" in self.radios:
            h.update(self.radios["hl2"].health())
        elif "anan" in self.radios:
            h.update(self.radios["anan"].health())
        return h

    def last_frame(self):
        return self.frames.get(0)

    def close(self):
        for r in self.radios.values():
            try:
                r.close()
            except Exception:
                pass


def hl2_lookup(sdr, chans, ch):
    """For slice sound: which Hermes receiver carries frequency slot ch. None if not a Hermes slot."""
    chans = chans[:MAX_CHANNELS]
    if not (0 <= ch < len(chans)):
        return None
    if isinstance(sdr, MultiRadio):
        kind = (chans[ch].get("radio") or "sdrplay")
        if kind.startswith("cat") and kind[3:].isdigit():             # a Flex in Control mode streams its slices' sound (0.6.0)
            r = sdr.radios.get(kind)
            src = r.audio_for(chans[ch].get("slot", ch)) if r is not None and hasattr(r, "audio_for") else None
            return ("flex", src) if src is not None else None
        if kind not in ("hl2", "anan"):
            return None
        hl2 = sdr.radios.get(kind)                  # the Hermes and the ANAN share the same sound code
        if hl2 is None:
            return None
        subset = [i for i, c in enumerate(chans) if (c.get("radio") or "sdrplay") == kind]
        if ch not in subset:
            return None
        return (hl2.client, subset.index(ch) % hl2.nrx, hl2.rate)
    if isinstance(sdr, HermesLite2):
        return (sdr.client, ch % sdr.nrx, sdr.rate)
    return None


# ----------------------------------------------------------------------------
# Position helpers
# ----------------------------------------------------------------------------
def distance_m(lat1, lon1, lat2, lon2):
    """Flat-earth distance - plenty accurate over a few feet to a few miles."""
    kx = 111320.0 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot((lon2 - lon1) * kx, (lat2 - lat1) * 111320.0)


def extrapolate(fix, now):
    """
    A 1-per-second GPS (like an iPhone) is up to 1 s old. At 45 mph that is 66 ft.
    We slide the position forward along the direction of travel by the fix's age.
    On a straight road this is very good; in a sharp turn it can be off by a few feet.
    """
    age = max(0.0, min(now - fix.t_rx, 1.5))
    d = fix.speed_mps * age
    if d < 0.2:
        return fix.lat, fix.lon
    brg = math.radians(fix.course_deg)
    lat = fix.lat + (d * math.cos(brg)) / 111320.0
    lon = fix.lon + (d * math.sin(brg)) / (111320.0 * math.cos(math.radians(fix.lat)))
    return lat, lon


# ----------------------------------------------------------------------------
# Little settings web page (open http://<this-Mac>:8775 in Safari)
# ----------------------------------------------------------------------------
PAGE = """<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1">
<title>RF logger</title>
<style>
body{font-family:-apple-system,Helvetica,Arial,sans-serif;margin:14px;max-width:640px}
h1{font-size:20px} .box{border:1px solid #ccc;border-radius:8px;padding:10px;margin:10px 0}
input{font-size:16px;padding:4px;width:90px} button{font-size:17px;padding:8px 14px;margin:4px 2px}
table{border-collapse:collapse} td,th{padding:3px 8px;text-align:left} .big{font-size:22px;font-weight:600}
.warn{color:#b00}
</style></head><body>
<h1>RFI Trail logger</h1>
<div class=box id=status>loading...</div>
<div class=box><b>Frequencies (up to 4)</b>
<form id=f><table id=ch><tr><th>MHz</th><th>Width kHz</th><th>Cal dB</th></tr></table>
<p>Save a dot every <input id=sp size=4> ft</p>
<button type=submit>Save changes</button> <button type=button id=pause>Pause / Resume</button>
</form><div id=msg></div></div>
<script>
const $=id=>document.getElementById(id);
let cfg=null;
function row(c,i){return `<tr><td><input name=mhz step=any value="${c.mhz}"></td>`+
 `<td><input name=bw step=any value="${c.bw_khz}"></td><td><input name=cal step=any value="${c.cal_db}"></td></tr>`}
function build(c){
  let h='<tr><th>MHz</th><th>Width kHz</th><th>Cal dB</th></tr>';
  for(let i=0;i<4;i++)h+=row(c.channels[i]||{mhz:'',bw_khz:'',cal_db:0},i);
  $('ch').innerHTML=h;$('sp').value=c.spacing_ft;}
async function poll(){
  try{const r=await fetch('/status');const s=await r.json();
   if(!cfg){cfg=s.settings;build(cfg);}
   let h='<div class=big>'+(s.settings.paused?'PAUSED':'Logging')+' &mdash; '+s.rows+' dots saved</div>';
   h+='GPS: '+s.gps_status+(s.speed_mph!=null?' &mdash; '+s.speed_mph.toFixed(0)+' mph':'')+
      (s.sats!=null?', '+s.sats+' satellites':'')+'<br>';
   h+='Radio: '+s.sdr+'<br>File: '+s.file+'<br><table>';
   for(const l of s.last){h+='<tr><td>'+l.mhz+' MHz</td><td><b>'+l.level.toFixed(1)+' dB</b></td></tr>';}
   h+='</table>'; $('status').innerHTML=h;
  }catch(e){$('status').innerHTML='<span class=warn>lost contact with logger</span>';}
}
$('f').onsubmit=async e=>{e.preventDefault();
  const m=[...document.getElementsByName('mhz')],b=[...document.getElementsByName('bw')],c=[...document.getElementsByName('cal')];
  const ch=[];for(let i=0;i<m.length;i++){if(m[i].value!=='')ch.push({mhz:+m[i].value,bw_khz:+(b[i].value||5),cal_db:+(c[i].value||0)});}
  const r=await fetch('/set',{method:'POST',body:JSON.stringify({channels:ch,spacing_ft:+$('sp').value})});
  $('msg').textContent=r.ok?'Saved.':'Could not save.';cfg=null;};
$('pause').onclick=async()=>{await fetch('/pause',{method:'POST'});};
setInterval(poll,1000);poll();
</script></body></html>"""


LOCK_DOWN = False          # set in main() when started with --local-only


def make_handler(settings, state, stop_event, sdr=None):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _ok(self, post):
            """Started by the panel (--local-only): only this computer's own name, and (for changes) the panel's marker
            header. This stops other web pages from stopping a drive or reading the position (CSRF / DNS rebinding)."""
            if not LOCK_DOWN:
                return True
            h = (self.headers.get("Host") or "").strip().lower()
            h = h[:h.find("]") + 1] if h.startswith("[") and "]" in h else h.split(":")[0]
            if h not in ("localhost", "127.0.0.1", "[::1]", ""):
                return False
            return (not post) or self.headers.get("X-NT") == "1"

        def do_GET(self):
            if not self._ok(False):
                return self._send(403, "Forbidden", "text/plain")
            if self.path.startswith("/status"):
                st = {k: v for k, v in state.items() if k != "track"}
                self._send(200, json.dumps(dict(st, settings=settings.get(), server_t=time.time())))
            elif self.path.startswith("/track"):
                try:
                    after = int(self.path.split("after=")[1].split("&")[0])
                except Exception:
                    after = 0
                tr = state.get("track", [])
                self._send(200, json.dumps({"pts": [e for e in tr[-1500:] if e[0] > after], "total": state.get("rows", 0),
                                            "marks": [[m["lat"], m["lon"], m["n"], m["note"]] for m in
                                                      ((META_STATE["meta"] or {}).get("marks") or [])]}))
            elif self.path.startswith("/slices"):
                import hl2_audio
                with PAN_FRAME["lock"]:
                    fr = [PAN_FRAME["all"][k] for k in sorted(PAN_FRAME["all"])]
                self._send(200, json.dumps({"frames": fr, "health": state.get("radio_health", {}),
                                            "sound": sound_by_slot(settings.get()["channels"], hl2_audio.SND.status())}))
            elif self.path.startswith("/slice_audio"):
                import hl2_audio
                try:
                    q = dict(p.split("=", 1) for p in self.path.split("?", 1)[1].split("&"))
                except Exception:
                    q = {}
                data, last = hl2_audio.SND.audio(max(0, pos_of_slot(settings.get()["channels"], int(q.get("ch", 0)))), int(q.get("after", 0)))
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Seq", str(last))
                self.send_header("X-Rate", str(hl2_audio.AUDIO_RATE))
                self.end_headers()
                self.wfile.write(data)
            elif self.path.startswith("/spectrum"):
                try:
                    after = int(self.path.split("after=")[1].split("&")[0])
                except Exception:
                    after = -1
                with PAN_FRAME["lock"]:
                    f = PAN_FRAME["f"]
                if f is None or f["seq"] == after:
                    self._send(200, json.dumps({"same": True, "seq": after if f is None else f["seq"]}))
                else:
                    self._send(200, json.dumps(f))
            else:
                self._send(200, PAGE, "text/html; charset=utf-8")

        def do_POST(self):
            if not self._ok(True):
                return self._send(403, "Forbidden", "text/plain")
            try:
                n = min(max(int(self.headers.get("Content-Length", 0)), 0), 5_000_000)
            except ValueError:
                n = 0
            body = self.rfile.read(n).decode() if n else ""
            try:
                if self.path == "/stop":
                    stop_event.set()
                elif self.path == "/mark":
                    req = json.loads(body or "{}")
                    pos = state.get("pos")
                    if not pos:
                        raise ValueError("There is no GPS position yet, so the spot cannot be marked.")
                    mk = meta_add_mark(pos, str(req.get("note", "")).strip()[:200], state.get("rows", 0))
                    self._send(200, json.dumps({"ok": True, "mark": mk}))
                    return
                elif self.path == "/slice_listen":
                    import hl2_audio
                    req = json.loads(body)
                    hl2_audio.SND.listen(max(0, pos_of_slot(settings.get()["channels"], int(req.get("channel", 0)))), bool(req.get("on")),
                                         req.get("mode"), req.get("bw"), req.get("agc"))
                elif self.path == "/slice_radio_mute":
                    import hl2_audio
                    req = json.loads(body)
                    hl2_audio.SND.radio_mute(max(0, pos_of_slot(settings.get()["channels"], int(req.get("channel", 0)))), bool(req.get("on")))
                elif self.path == "/slice_mode":
                    import hl2_audio
                    req = json.loads(body)
                    hl2_audio.SND.set_mode(max(0, pos_of_slot(settings.get()["channels"], int(req.get("channel", 0)))), req.get("mode"), req.get("bw"), req.get("agc"))
                elif self.path == "/slice_rec":
                    import hl2_audio
                    req = json.loads(body)
                    slot = int(req.get("channel", 0))
                    chans = settings.get()["channels"]
                    ch = max(0, pos_of_slot(chans, slot))              # the sound engine counts positions in the radio's list
                    mhz = chans[ch]["mhz"] if 0 <= ch < len(chans) else 0
                    name = hl2_audio.SND.record(ch, bool(req.get("on")),
                                                "slice%d_%gMHz" % (slot + 1, mhz),
                                                req.get("mode"), req.get("bw"), req.get("agc"))
                    return self._send(200, json.dumps({"file": name or ""}))
                elif self.path == "/pause":
                    cur = settings.get()
                    req = json.loads(body) if body else {}
                    if req.get("resume"):                  # "resume now": carry on even though we are standing still
                        state["force_resume"] = True
                    settings.update({"paused": bool(req["paused"]) if "paused" in req else not cur["paused"]})
                elif self.path == "/pan":
                    req = json.loads(body)
                    ch = int(req.get("channel", -1))
                    settings.update({"pan_channel": ch if 0 <= ch < MAX_CHANNELS else -1})
                    if ch < 0:
                        with PAN_FRAME["lock"]:
                            PAN_FRAME["f"] = None
                elif self.path == "/set":
                    req = json.loads(body)
                    upd = {}
                    if "channels" in req:
                        chans = []
                        for c in req.get("channels", [])[:MAX_CHANNELS]:
                            mhz = float(c["mhz"])
                            if not (0.001 <= mhz <= 2000):
                                raise ValueError("frequency must be 0.001 to 2000 MHz")
                            chans.append({"mhz": mhz,
                                          "bw_khz": max(0.5, float(c.get("bw_khz", 5))),
                                          "cal_db": float(c.get("cal_db", 0)),
                                          "mode": str(c.get("mode") or "AM").upper() if str(c.get("mode") or "AM").upper() in ("AM", "SAM", "USB", "LSB", "NFM") else "AM",
                                          "radio": c.get("radio") if c.get("radio") in ("hl2", "anan", "sdrplay") + RTL_IDS else "sdrplay",
                                          "slot": int(c.get("slot") or (len(chans) + 1))})
                        if not chans:
                            raise ValueError("need at least one frequency")
                        upd["channels"] = chans
                    if "sample_mode" in req:
                        upd["sample_mode"] = "time" if str(req["sample_mode"]) == "time" else "distance"
                    if "interval_s" in req:
                        upd["interval_s"] = min(max(0.5, float(req["interval_s"])), 3600.0)
                    if "auto_pause" in req:
                        upd["auto_pause"] = bool(req["auto_pause"])
                    if "auto_pause_s" in req:
                        upd["auto_pause_s"] = min(max(3.0, float(req["auto_pause_s"])), 600.0)
                    if "spacing_ft" in req:
                        upd["spacing_ft"] = min(max(2.0, float(req["spacing_ft"])), 5280.0)
                    if "if_gain_db" in req:
                        upd["if_gain_db"] = int(min(max(int(req["if_gain_db"]), 20), 59))
                    if "rf_gain_state" in req:
                        upd["rf_gain_state"] = int(min(max(int(req["rf_gain_state"]), 0), 27))
                    if "hl2_gain_db" in req:
                        upd["hl2_gain_db"] = int(min(max(int(req["hl2_gain_db"]), -12), 48))
                    if isinstance(req.get("rtl_gain_db"), dict):
                        upd["rtl_gain_db"] = {k: int(min(max(int(v), 0), 49)) for k, v in req["rtl_gain_db"].items() if k in RTL_IDS}
                    if upd:
                        try:
                            meta_note_change(settings.get(), upd)
                        except Exception:
                            pass
                        settings.update(upd)
                self._send(200, "{}")
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
    return H


# The drive's info file (.meta.json) records how the drive was set up, and any gain changes made during it,
# so the settings that produced a map can be looked up later.
META_STATE = {"path": None, "meta": None}
GAIN_KEYS = ("if_gain_db", "rf_gain_state", "hl2_gain_db", "rtl_gain_db")


def meta_save():
    st = META_STATE
    if not st["path"] or st["meta"] is None:
        return
    try:
        try:
            with open(st["path"]) as mf:                  # keep any notes edited meanwhile
                old = json.load(mf)
        except Exception:
            old = {}
        old.update(st["meta"])
        old["notes"] = old.get("notes", "")
        with open(st["path"], "w") as mf:
            json.dump(old, mf, indent=2)
    except Exception:
        pass


def meta_add_mark(pos, note, dot_no):
    """'Mark this spot': a flag at the current position, saved at once in the drive's info file."""
    st = META_STATE
    if st["meta"] is None:
        raise ValueError("No drive is being recorded.")
    marks = st["meta"].setdefault("marks", [])
    mk = {"n": len(marks) + 1, "t_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "lat": round(pos[0], 7), "lon": round(pos[1], 7), "note": note, "dot": dot_no}
    marks.append(mk)
    meta_save()
    return mk


def meta_note_change(before, upd):
    """Called when the settings change while logging: remember gain and slot changes with their time."""
    st = META_STATE
    if st["meta"] is None:
        return
    ch = {}
    for k in GAIN_KEYS:
        if k in upd and upd[k] != before.get(k):
            ch[k] = upd[k]
    if "channels" in upd:
        old = [(c.get("slot"), c.get("mhz"), c.get("radio")) for c in before.get("channels", [])]
        new = [(c.get("slot"), c.get("mhz"), c.get("radio")) for c in upd["channels"]]
        if old != new:
            ch["slots"] = [{"slot": c.get("slot"), "mhz": c.get("mhz"), "radio": c.get("radio")} for c in upd["channels"]]
    if ch:
        ch = dict({"t_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, **ch)
        st["meta"].setdefault("changes", []).append(ch)
        meta_save()


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


# ----------------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------------
def main():
    global KNOWN_HL2
    ap = argparse.ArgumentParser(description="Drive-route RFI Trail logger")
    ap.add_argument("--gps", required=True,
                    help="GPS source:  tcp:IP:PORT (iPhone GPS2IP) | "
                         "serial:/dev/cu.usbmodemXXXX[:baud] (USB GPS) | sim")
    ap.add_argument("--sdr", default="sdrplay", choices=["sdrplay", "hl2", "multi", "sim"],
                    help="radio: sdrplay, hl2 (Hermes Lite 2 over the network), multi (each frequency "
                         "slot names its radio) or sim (fake data)")
    ap.add_argument("--hl2-ip", default="", help="Hermes Lite 2 address (empty = search the network)")
    ap.add_argument("--hl2-rate", type=int, default=96000, choices=[48000, 96000, 192000, 384000],
                    help="Hermes Lite 2 sample rate per receiver")
    ap.add_argument("--hl2-port", type=int, default=1024, help=argparse.SUPPRESS)
    ap.add_argument("--hl2-known", default="", help=argparse.SUPPRESS)
    ap.add_argument("--outdir", default="logs", help="folder for CSV files")
    ap.add_argument("--settings", default="settings.json", help="saved frequency settings")
    ap.add_argument("--port", type=int, default=8775, help="settings web page port")
    ap.add_argument("--local-only", action="store_true",
                    help="settings page reachable only from this Mac")
    ap.add_argument("--name", default="", help="route name (goes into the file name)")
    ap.add_argument("--sim-speed", type=float, default=0,
                    help="practice mode only: play the drive this many times faster than real time "
                         "(0 = as fast as possible)")
    ap.add_argument("--no-extrapolate", action="store_true",
                    help="use raw GPS positions (no sliding forward by fix age)")
    args = ap.parse_args()
    L.setup("logger")

    settings = Settings(args.settings)

    # --- GPS
    if args.gps == "sim":
        gps = SimGps()
    else:
        gps = NmeaGps(args.gps)
        gps.start()

    # --- Radio
    if args.hl2_known:
        try:
            _ip, _n = args.hl2_known.split(",")
            KNOWN_HL2 = (_ip, int(_n))
        except ValueError:
            pass
    if args.sdr == "sim":
        sdr = SimSdr()
    elif args.sdr == "hl2":
        try:
            sdr = HermesLite2(settings.get(), args.hl2_ip, args.hl2_rate, args.hl2_port)
        except RuntimeError as e:
            sys.exit("\nERROR: %s\n" % e)
    elif args.sdr == "multi":
        try:
            sdr = MultiRadio(settings.get(), args.hl2_ip, args.hl2_rate, args.hl2_port)
        except RuntimeError as e:
            sys.exit("\nERROR: %s\n" % e)
    else:
        sdr = SoapySdr(settings.get())

    # --- Output file
    os.makedirs(args.outdir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", args.name).strip("-")[:40]
    base = f"drive_{stamp}" + (f"_{slug}" if slug else "") + ("_PRACTICE" if args.gps == "sim" else "")
    path = os.path.join(args.outdir, base + ".csv")
    meta_path = os.path.join(args.outdir, base + ".meta.json")
    meta = {"name": args.name or base, "notes": "", "started_local": datetime.now().isoformat(timespec="seconds"),
            "gps": args.gps if args.gps == "sim" else args.gps.split(":")[0],
            "radio": sdr.name, "channels": settings.get()["channels"]}
    _s = settings.get()
    meta["version"] = C.VERSION
    meta["settings"] = {"hl2_gain_db": _s.get("hl2_gain_db"), "if_gain_db": _s.get("if_gain_db"),
                        "rf_gain_state": _s.get("rf_gain_state"), "rtl_gain_db": _s.get("rtl_gain_db") or {},
                        "hl2_rate": args.hl2_rate, "spacing_ft": _s.get("spacing_ft"),
                        "sample_mode": _s.get("sample_mode"), "interval_s": _s.get("interval_s")}
    meta["slots"] = [{"slot": c.get("slot", i + 1), "mhz": c.get("mhz"), "radio": c.get("radio"),
                      "bw_khz": c.get("bw_khz"), "mode": c.get("mode")} for i, c in enumerate(_s["channels"])]
    META_STATE["path"], META_STATE["meta"] = meta_path, meta
    try:
        with open(meta_path, "w") as mf:
            json.dump(meta, mf, indent=2)
    except OSError:
        pass
    fh = open(path, "w", newline="")
    w = csv.writer(fh)
    # time_utc     = the moment THIS reading was taken (to the millisecond)
    # pos_time_utc = the moment the lat/lon on the line refer to (also to the millisecond)
    # Together they let the map builder work out speed and re-space the dots by distance later.
    # slot = the slot number (1-4) the frequency has on the control panel; radio = which radio read it
    # (hl2, sdrplay, rtl1..rtl4). Both let you pick out one slot or one radio in later processing.
    w.writerow(["time_utc", "lat", "lon", "speed_mph", "freq_mhz", "bw_khz",
                "level_dbfs", "level_cal", "sats", "hdop", "pos_time_utc", "slot", "radio", "level_s"])
    # level_s = level_cal shown in S-units (S9 = -73 dBm below 30 MHz, -93 dBm above; 6 dB per S-unit). Only a
    # display convenience: the map and every calculation use the dB numbers. Meaningful once the slot is calibrated.
    fh.flush()

    # --- Shared status for the web page
    state = {"rows": 0, "gps_status": "starting", "speed_mph": None, "sats": None,
             "sdr": sdr.name, "file": path, "last": []}
    stop_event = threading.Event()
    import hl2_audio
    hl2_audio.SND.attach(lambda ch: hl2_lookup(sdr, settings.get()["channels"], ch), C.sub_dir("Recordings"))
    global LOCK_DOWN
    LOCK_DOWN = bool(args.local_only)
    srv = ThreadingHTTPServer(("127.0.0.1" if args.local_only else "0.0.0.0", args.port),
                              make_handler(settings, state, stop_event, sdr))
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    if panel_owns_radios():
        # 3.0.0l: the readings come from the control panel. If the panel is gone (killed, crashed), nothing more can be read, so finish
        # and save the file instead of running on as a lone program that holds the GPS.
        def _panel_watch():
            import urllib.request
            misses = 0
            while not stop_event.is_set():
                time.sleep(5)
                try:
                    urllib.request.urlopen(os.environ["NT_PANEL"].rstrip("/") + "/api/ping", timeout=3).read()
                    misses = 0
                except Exception:
                    misses += 1
                    if misses >= 4:                      # about 20 seconds without an answer
                        print("The control panel is gone, so logging is ending and the file is being saved.", flush=True)
                        stop_event.set()
                        return
        threading.Thread(target=_panel_watch, daemon=True).start()

    print("=" * 62)
    print(f" Logging to   : {path}")
    print(f" Radio        : {sdr.name}")
    print(f" Settings page: http://localhost:{args.port}   (iPhone/iPad: "
          f"http://{lan_ip()}:{args.port})")
    print(" Press Ctrl+C to stop. The CSV is saved as it goes.")
    print("=" * 62)

    # Keep the computer awake while logging (a sleeping computer stops the log)
    try:
        if C.IS_MAC:
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        elif C.IS_WIN:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    except Exception:
        pass

    pan_state = {"t": 0.0}

    def pan_idle(cfg, lat, lon):
        """While waiting for the next dot, keep the live band picture moving. True if we did work."""
        chans0 = cfg["channels"][:MAX_CHANNELS]
        if chans0 and all(panel_owns(c.get("radio", "")) for c in chans0):
            return False                                  # 3.0.0k: the control panel draws its own live picture from the radios it owns; asking it for 20+ readings a second only slowed the radio
        ci = cfg.get("pan_channel", -1)
        chans = cfg["channels"][:MAX_CHANNELS]
        if getattr(sdr, "multi", False):
            if time.time() - pan_state["t"] < 0.05:
                return False
            pan_state["t"] = time.time()
            try:
                sdr.pos = (lat, lon)
                for k, (lv, _t, fr) in enumerate(sdr.measure_all(chans, cfg)):
                    if fr:
                        publish_spectrum(fr[0], fr[1], fr[2], chans[k]["mhz"] * 1e6, chans[k]["bw_khz"] * 1e3, fr[3], slot_idx(chans[k], k),
                                         chans[k].get("radio", ""))
                    elif lv == lv and str(chans[k].get("radio", "")).startswith("cat"):          # a CAT radio: meter only
                        publish_meter(lv, chans[k]["mhz"] * 1e6, chans[k]["bw_khz"] * 1e3, slot_idx(chans[k], k), chans[k].get("radio", ""))
                if hasattr(sdr, "health"):
                    state["radio_health"] = sdr.health()
            except Exception:
                return False
            return True
        if (cfg.get("paused") or state.get("auto_paused")) and chans and hasattr(sdr, "spectrum"):
            # paused: the radio is free, so every slot gets its full picture again (one frequency after another)
            if time.time() - pan_state["t"] < 0.02:
                return False
            pan_state["t"] = time.time()
            k = pan_state.get("rr", 0) % len(chans)
            pan_state["rr"] = k + 1
            ch = chans[k]
            try:
                lo, rate, spec, level = sdr.spectrum(ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, lat, lon, cfg)
                publish_spectrum(lo, rate, spec, ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, level, slot_idx(ch, k), ch.get("radio", ""))
            except Exception:
                return False
            return True
        cp = pos_of_slot(chans, ci)                      # ci is a panel slot; find where that slot sits in the radio's list
        if cp < 0 or not hasattr(sdr, "spectrum"):
            return False
        if time.time() - pan_state["t"] < 0.04:
            return False
        pan_state["t"] = time.time()
        ch = chans[cp]
        try:
            lo, rate, spec, level = sdr.spectrum(ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, lat, lon, cfg)
            publish_spectrum(lo, rate, spec, ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, level, ci)
        except Exception:
            return False
        return True

    last_lat = last_lon = None
    last_t = None
    dots = 0
    last_print = 0.0
    still_since, auto_paused = None, False
    gaps = []
    dist_ft = 0.0
    state["started_t"] = time.time()
    try:
        while not stop_event.is_set():
            cfg = settings.get()
            fix = gps.latest()
            if args.gps == "sim" and args.sim_speed > 0:
                time.sleep(0.1 / args.sim_speed)
            state["gps_status"] = getattr(gps, "status", "")
            if fix is not None:                     # live speed, satellites and position, even while waiting for the next dot
                state["speed_mph"] = fix.speed_mps * MPH_PER_MPS
                state["sats"], state["hdop"] = fix.sats, fix.hdop
                state["gps_age_s"] = 0.0 if args.gps == "sim" else round(max(0.0, time.time() - fix.t_rx), 1)
                state["pos"] = ([fix.lat, fix.lon] if (args.gps == "sim" or args.no_extrapolate)
                                else list(extrapolate(fix, time.time())))
            if getattr(gps, "finished", False):
                print("Simulated route finished.")
                break
            if state.pop("force_resume", False):
                still_since, auto_paused = time.time(), False
            # automatic pause: the vehicle has been standing still for auto_pause_s seconds (not in time mode, which is for standing still)
            if fix is not None and cfg.get("auto_pause") and cfg.get("sample_mode") != "time" and fix.speed_mps is not None:
                if fix.speed_mps >= AUTO_PAUSE_MPS:
                    still_since, auto_paused = None, False
                elif still_since is None:
                    still_since = time.time()
                elif time.time() - still_since >= float(cfg.get("auto_pause_s", 10.0)):
                    auto_paused = True
            else:
                still_since, auto_paused = None, False
            state["auto_paused"] = auto_paused
            if fix is None or cfg["paused"] or auto_paused:
                pan_idle(cfg, 0.0, 0.0)
                time.sleep(0.05)
                continue

            now = time.time()
            if args.gps == "sim" or args.no_extrapolate:
                lat, lon = fix.lat, fix.lon
            else:
                lat, lon = extrapolate(fix, now)

            moved = (distance_m(last_lat, last_lon, lat, lon) * FT_PER_M
                     if last_lat is not None else 1e9)
            if cfg.get("sample_mode") == "time":
                # time mode: one reading every interval_s seconds, even when standing still
                wait_more = (last_t is not None and
                             (time.time() - last_t) < float(cfg.get("interval_s", 5.0)))
            else:
                wait_more = moved < cfg["spacing_ft"]
            if wait_more:
                if not pan_idle(cfg, lat, lon) and args.gps != "sim":
                    time.sleep(0.01)
                continue

            # --- one measurement cycle: every frequency in turn
            pos_iso = _iso_ms()
            t_cycle0 = time.time()
            last = []
            chans = cfg["channels"][:MAX_CHANNELS]
            if getattr(sdr, "multi", False):
                # all channels read at the same moment (Hermes Lite 2, practice radio)
                sdr.pos = (lat, lon)
                results = sdr.measure_all(chans, cfg)
            else:
                results = None
            for ci, ch in enumerate(chans):
                if results is not None:
                    level, t_read, fr = results[ci]
                    if fr:
                        publish_spectrum(fr[0], fr[1], fr[2], ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, fr[3], slot_idx(ch, ci),
                                         ch.get("radio", ""))
                else:
                    level = sdr.measure(ch["mhz"] * 1e6 + band_shift_hz(ch), ch["bw_khz"] * 1e3, lat, lon, cfg)
                    t_read = time.time()
                if math.isnan(level):
                    continue
                if results is None and slot_idx(ch, ci) == cfg.get("pan_channel", -1):
                    lf = sdr.last_frame() if hasattr(sdr, "last_frame") else None
                    if lf:
                        publish_spectrum(lf[0], lf[1], lf[2], ch["mhz"] * 1e6, ch["bw_khz"] * 1e3, lf[3], slot_idx(ch, ci))
                w.writerow([_iso_ms(t_read), f"{lat:.7f}", f"{lon:.7f}", f"{fix.speed_mps*MPH_PER_MPS:.1f}",
                            f"{ch['mhz']:.4f}", f"{ch['bw_khz']:.1f}",
                            f"{level:.2f}", f"{level + ch['cal_db']:.2f}",
                            "" if fix.sats is None else fix.sats,
                            "" if fix.hdop is None else fix.hdop, pos_iso,
                            ch.get("slot", ci + 1), ch.get("radio", ""),
                            C.s_unit_text(level + ch["cal_db"], ch["mhz"])])
                last.append({"ch": slot_idx(ch, ci), "pos": ci, "mhz": ch["mhz"], "level": level + ch["cal_db"], "t": t_read})
            if hasattr(sdr, "health"):
                state["radio_health"] = sdr.health()
            fh.flush()
            cyc = time.time() - t_cycle0                      # how long one round of readings took
            state["cycle_s"] = round(cyc if state.get("cycle_s") is None else 0.7 * state["cycle_s"] + 0.3 * cyc, 3)
            if moved < 1e8:                                    # the real distance since the previous dot
                dist_ft += moved
                state["dist_ft"] = round(dist_ft, 1)
                gaps.append(moved)
                del gaps[:-5]
                state["gap_ft"] = round(sorted(gaps)[len(gaps) // 2], 1)
            last_lat, last_lon = lat, lon
            last_t = time.time()
            dots += 1
            lv = [None] * len(chans)
            for x in last:
                if 0 <= x["pos"] < len(lv):
                    lv[x["pos"]] = round(x["level"], 1)
            track = state.setdefault("track", [])
            track.append([dots, round(lat, 6), round(lon, 6), lv])
            if len(track) > 30000:
                del track[:5000]
            state.update(rows=dots, speed_mph=fix.speed_mps * MPH_PER_MPS,
                         sats=fix.sats, last=last, last_dot_t=time.time())
            if time.time() - last_print > 2:
                last_print = time.time()
                txt = "  ".join(f"{x['mhz']:g}MHz={x['level']:.1f}" for x in last)
                print(f"\r dots={dots:5d}  {fix.speed_mps*MPH_PER_MPS:3.0f} mph  {txt}   ",
                      end="", flush=True)
    except KeyboardInterrupt:
        pass
    except Exception:
        L.exception("the logging loop crashed")
        raise
    finally:
        try:
            import hl2_audio
            hl2_audio.SND.stop_all()               # finish any slice recordings cleanly
        except Exception:
            pass
        fh.close()
        try:
            meta["rows_saved"] = dots
            meta["ended_local"] = datetime.now().isoformat(timespec="seconds")
            _e = settings.get()
            meta["settings_end"] = {"hl2_gain_db": _e.get("hl2_gain_db"), "if_gain_db": _e.get("if_gain_db"),
                                    "rf_gain_state": _e.get("rf_gain_state"), "rtl_gain_db": _e.get("rtl_gain_db") or {}}
            with open(meta_path) as mf:                       # keep any notes edited meanwhile
                old = json.load(mf)
            old.update({k: meta[k] for k in ("rows_saved", "ended_local", "settings_end")})
            if meta.get("changes"):
                old["changes"] = meta["changes"]
            with open(meta_path, "w") as mf:
                json.dump(old, mf, indent=2)
        except Exception:
            pass
        if hasattr(sdr, "close"):
            sdr.close()
        srv.shutdown()
        print(f"\nDone. {dots} positions saved to {path}")
        print(f"Next:  python3 make_map.py {path}")


if __name__ == "__main__":
    main()
