"""
Panadapter: a live picture of a band of frequencies (spectrum + waterfall) with a
built-in receiver (AM, USB, LSB, CW, narrow FM) so you can listen to what you see.

It is used from the control panel (nt_app.py). It talks to the SDRplay through
SoapySDR, exactly like the logger does, or makes up fake signals in practice mode.

The radio can only do ONE job at a time, so the panel stops the panadapter before
logging starts, and refuses to start it while logging is running.
"""
import base64
import collections
import math
import os
import sys
import subprocess
import threading
import time

import numpy as np

import nt_common as C
import nt_log as L

NO_HELPER = bool(os.environ.get("RFI_TRAIL_NO_HELPER"))        # 3.0: set to run the radios inside the main program again (for testing)

FFT_N = 4096                    # spectrum resolution (bins across the whole span)
AUDIO_RATE = 62500              # samples per second of the audio sent to the browser
BLOCK_S = 0.04                  # one block of radio samples = 40 ms
SPANS = [250_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000]
MODES = ("AM", "SAM", "USB", "LSB", "CW", "NFM", "WFM")
DB_LO, DB_HI = -120.0, 0.0      # spectrum is sent as bytes: DB_LO -> 0, DB_HI -> 255
CW_PITCH = 700.0                # the tone you hear in CW mode
AUDIO_NFFT = 1024               # audio spectrum: 0 to AUDIO_RATE/2 in 1024-point FFT
AUDIO_BINS = 128                # we show the lowest 128 bins = 0 to about 7.8 kHz
IDLE_STOP_S = 25                # free the radio if the browser stops asking for frames
HW_BW = [200_000, 300_000, 600_000, 1_536_000, 5_000_000, 6_000_000, 7_000_000, 8_000_000]


def _dbfs_to_byte(db):
    return np.clip((db - DB_LO) * (255.0 / (DB_HI - DB_LO)), 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------
# Radio sources
# ----------------------------------------------------------------------------
class MockSource:
    """Pretend radio: a handful of fake stations so every control can be tried without hardware."""
    name = "Practice radio (fake signals)"

    STATIONS = [
        # (absolute Hz, kind, amplitude)
        (1_010_000, "AM", 0.05), (1_080_000, "AM", 0.03),
        (3_700_000, "BUZZ", 0.004), (3_850_000, "LSB", 0.02),
        (7_040_000, "CW", 0.02), (7_150_000, "AM", 0.01), (7_200_000, "USB", 0.02),
        (7_255_000, "AM", 0.03), (7_285_000, "USB", 0.012),
        (14_250_000, "USB", 0.02), (14_030_000, "CW", 0.015),
        (28_400_000, "USB", 0.01),
        (127_000_000, "AM", 0.03), (146_520_000, "NFM", 0.04), (146_940_000, "NFM", 0.02),
    ]

    def __init__(self, center, rate, **kw):
        self.center, self.rate = float(center), int(rate)
        self.t = 0.0
        self._next = time.time()
        self.rng = np.random.default_rng(1)

    def set_center(self, hz):
        self.center = float(hz)

    def set_rate(self, rate):
        self.rate = int(rate)
        self._next = time.time()

    def set_gain(self, **kw):
        pass

    def read(self, n):
        fs = self.rate
        self._next += n / fs
        wait = self._next - time.time()
        if wait > 0:
            time.sleep(wait)
        elif wait < -1.0:
            self._next = time.time()
        t = self.t + np.arange(n) / fs
        self.t += n / fs
        x = (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) * 7e-4
        half = fs * 0.48
        for f, kind, amp in self.STATIONS:
            off = f - self.center
            if abs(off) > half:
                continue
            carrier = np.exp(2j * np.pi * off * t)
            if kind == "AM":
                msg = 0.5 * np.sin(2 * np.pi * (400 + 200 * (f % 7)) * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.3 * t))
                x += amp * (1 + msg) * carrier
            elif kind in ("USB", "LSB"):
                s = 1 if kind == "USB" else -1
                # a real audio tone at frequency fa above (USB) or below (LSB) the carrier frequency
                sig = np.zeros(n, dtype=np.complex128)
                for k, fa in enumerate((500, 900, 1400, 2000)):
                    env = 0.5 + 0.5 * np.sin(2 * np.pi * (0.7 + 0.3 * k) * t + k)
                    sig += env * np.exp(2j * np.pi * s * fa * t)
                x += amp * 0.5 * sig * carrier
            elif kind == "CW":
                # about 12 words per minute: dit dah dit pause pattern, 0.5 s per cycle
                ph = (t * 2.0) % 2.0
                key = ((ph < 0.1) | ((ph > 0.3) & (ph < 0.6)) | ((ph > 0.8) & (ph < 0.9))).astype(float)
                x += amp * key * carrier
            elif kind == "NFM":
                dev = 3000.0
                x += amp * np.exp(2j * np.pi * off * t + 2j * np.pi * np.cumsum(dev * np.sin(2 * np.pi * 1000 * t)) / fs)
            elif kind == "BUZZ":
                # powerline-style noise: 120 Hz bursts of wideband hash
                bursts = ((t * 120.0) % 1.0 < 0.15).astype(float)
                noise = self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)
                x += amp * bursts * noise * 6
        return x.astype(np.complex64)

    def close(self):
        pass


class SdrplaySource:
    """Real SDRplay through SoapySDR."""

    def __init__(self, center, rate, auto_gain=True, if_gain=40, rf_state=0, **kw):
        SoapySDR, note = C.find_soapy()
        if SoapySDR is None:
            raise ValueError("The radio library (SoapySDR) is not available. " + str(note) +
                             " Press 'Health check' for help, or tick Practice mode.")
        from SoapySDR import SOAPY_SDR_RX, SOAPY_SDR_CF32
        self.S, self.RX, self.CF32 = SoapySDR, SOAPY_SDR_RX, SOAPY_SDR_CF32
        devs = SoapySDR.Device.enumerate("driver=sdrplay")
        if not devs:
            raise ValueError("No SDRplay found. Is it plugged in directly, and is another program "
                             "(or a second copy of this one) using it? Press 'Health check' for help.")
        d0 = dict(devs[0])
        self.name = "SDRplay " + str(d0.get("label", d0.get("serial", "")))
        self.dev = SoapySDR.Device(devs[0])
        self.stream = None
        self.rate = int(rate)
        self.center = float(center)
        self._buf = np.zeros(1, np.complex64)
        self._apply_rate(self.rate)
        try:
            self.dev.setDCOffsetMode(self.RX, 0, True)
        except Exception:
            pass
        self.set_gain(auto_gain=auto_gain, if_gain=if_gain, rf_state=rf_state)
        self.dev.setFrequency(self.RX, 0, self.center)
        self.stream = self.dev.setupStream(self.RX, self.CF32)
        self.dev.activateStream(self.stream)

    def _apply_rate(self, rate):
        self.dev.setSampleRate(self.RX, 0, float(rate))
        for bw in HW_BW:
            if bw >= 0.75 * rate:
                try:
                    self.dev.setBandwidth(self.RX, 0, float(bw))
                except Exception:
                    pass
                break

    def set_center(self, hz):
        self.center = float(hz)
        self.dev.setFrequency(self.RX, 0, self.center)

    def set_rate(self, rate):
        try:
            self.dev.deactivateStream(self.stream)
            self.dev.closeStream(self.stream)
        except Exception:
            pass
        self.rate = int(rate)
        self._apply_rate(self.rate)
        self.dev.setFrequency(self.RX, 0, self.center)
        self.stream = self.dev.setupStream(self.RX, self.CF32)
        self.dev.activateStream(self.stream)

    def set_gain(self, auto_gain=True, if_gain=40, rf_state=0, **kw):
        try:
            self.dev.setGainMode(self.RX, 0, bool(auto_gain))
        except Exception:
            pass
        if not auto_gain:
            for name, val in (("IFGR", if_gain), ("RFGR", rf_state)):
                try:
                    self.dev.setGain(self.RX, 0, name, float(val))
                except Exception:
                    pass

    def read(self, n):
        if self._buf.size != n:
            self._buf = np.zeros(n, np.complex64)
        got, tries = 0, 0
        while got < n:
            sr = self.dev.readStream(self.stream, [self._buf[got:]], n - got, timeoutUs=500_000)
            if sr.ret > 0:
                got += sr.ret
                tries = 0
            else:
                tries += 1
                if tries > 6:
                    raise RuntimeError("The radio stopped sending data (error %s). Was it unplugged?" % sr.ret)
        return self._buf.copy()

    def close(self):
        # 2.0.0n: close in small steps, each on its own, with a short pause between them. On Windows the RTL-SDR driver stops its
        # reading thread in the background; letting go of the dongle while that is still finishing made the whole program crash
        # ("access violation" in SoapySDR unmake) when a live view was stopped.
        dev, st = self.dev, self.stream
        self.stream = None
        if dev is None:
            return
        for step in ("deactivate", "close"):
            try:
                if st is not None:
                    if step == "deactivate":
                        dev.deactivateStream(st)
                    else:
                        dev.closeStream(st)
            except Exception:
                pass
            time.sleep(0.2)
        self.dev = None                              # the dongle itself stays open in nt_common.rtl_device (see there)


class RtlSource(SdrplaySource):
    """An RTL-SDR dongle through SoapySDR, for the listening panadapter (same streaming as the SDRplay)."""
    DIRECT_BELOW_HZ = 24_000_000                 # an RTL-SDR Blog V3 hears HF only through "direct sampling"

    def __init__(self, center, rate, radio="rtl1", gain_db=30.0, auto_gain=False, **kw):
        SoapySDR, note = C.find_soapy()
        if SoapySDR is None:
            raise ValueError("The radio library (SoapySDR) is not available. " + str(note) +
                             " Press 'Health check' for help, or tick Practice mode.")
        from SoapySDR import SOAPY_SDR_RX, SOAPY_SDR_CF32
        self.S, self.RX, self.CF32 = SoapySDR, SOAPY_SDR_RX, SOAPY_SDR_CF32
        import nt_logger as RL
        devs, dnote = RL.rtl_list()
        k = C.RTL_IDS.index(radio) if radio in C.RTL_IDS else 0
        if not devs:
            raise ValueError("No RTL-SDR dongle was found. Is it plugged in directly, and is another program using it? " + str(dnote))
        if k >= len(devs):
            raise ValueError("The slot says RTL-SDR %d, but only %d dongle%s found." % (k + 1, len(devs), " was" if len(devs) == 1 else "s were"))
        pick = devs[k]
        if pick.get("held") and not pick.get("mine"):
            raise ValueError("RTL-SDR %d is already open in another slot or program." % (k + 1))
        unique = bool(pick["serial"]) and sum(1 for d in devs if d["serial"] == pick["serial"]) == 1
        args = {"driver": "rtlsdr", "serial": pick["serial"]} if unique else {"driver": "rtlsdr", "rtl": str(pick["pos"])}
        self.name = "RTL-SDR %d (%s)" % (k + 1, pick["serial"] or pick["label"])
        self.dev = C.rtl_device(SoapySDR, args, pos=pick["pos"])           # opened once and kept (a dongle handle that is let go crashes the program on Windows)
        self.stream = None
        self._st = C.rtl_state(self.dev)                  # what the dongle was last set to: a dongle that is already set is not set again (2.0.0q)
        self._direct = self._st.get("direct")
        self.rate = rtl_rate(rate)
        self.center = float(center)
        self._buf = np.zeros(1, np.complex64)
        self._dc = None
        self._apply_rate(self.rate)
        self.set_gain(auto_gain=auto_gain, gain_db=gain_db)
        self._tune()
        self.stream = self.dev.setupStream(self.RX, self.CF32)
        self.dev.activateStream(self.stream)

    def _apply_rate(self, rate):
        if self._st.get("rate") == int(rate):          # the dongle already runs at this speed: setting it again crashed the program on Windows
            return
        self.dev.setSampleRate(self.RX, 0, float(rate))
        try:
            self.dev.setBandwidth(self.RX, 0, float(rate) * 0.9)
        except Exception:
            pass
        self._st["rate"] = int(rate)

    def _tune(self):
        want = 2 if self.center < self.DIRECT_BELOW_HZ else 0
        if want != self._direct:
            try:
                self.dev.writeSetting("direct_samp", str(want))
            except Exception:
                pass
            self._direct = want
            self._st["direct"] = want
        if self._st.get("freq") != self.center:
            self.dev.setFrequency(self.RX, 0, self.center)
            self._st["freq"] = self.center

    def set_center(self, hz):
        self.center = float(hz)
        self._tune()
        self._dc = None                                # the spike changes with the frequency: measure it again

    def set_rate(self, rate):
        SdrplaySource.set_rate(self, rtl_rate(rate))
        self._dc = None

    def read(self, n):
        """An RTL-SDR has a fixed spike (a constant offset) at the very centre of its picture, made by the dongle's own electronics.
        Left in, it is what the signal meter reads when a slot is tuned to the centre, and it hides a weak AM carrier there.
        It is measured as a slow average (about 1 s) and taken away: a real carrier that is more than a hertz from the centre is not touched."""
        x = SdrplaySource.read(self, n)
        m = complex(x.mean())
        if self._dc is None:
            self._dc = m
        else:
            a = 1.0 - math.exp(-(n / float(self.rate)) / 1.0)
            self._dc += a * (m - self._dc)
        return x - np.complex64(self._dc)

    def set_gain(self, auto_gain=False, gain_db=30.0, **kw):
        try:
            self.dev.setGainMode(self.RX, 0, bool(auto_gain))
        except Exception:
            pass
        if not auto_gain:
            try:
                self.dev.setGain(self.RX, 0, float(gain_db))
            except Exception:
                pass


# ----------------------------------------------------------------------------
# 3.0: one helper process per radio. The native radio driver (SoapySDR on Windows) can crash the whole program with an
# "access violation" when a dongle is opened, re-opened or let go. Run in a helper process of its own, such a crash only
# ends the helper: this program notices, says so, and every other radio carries on.
# ----------------------------------------------------------------------------
def _is_rtl(src):
    return isinstance(src, RtlSource) or getattr(src, "kind", "") == "rtl"


def _make_source(kind, kw):
    if kind == "rtl":
        return RtlSource(kw["center"], kw["rate"], radio=kw["radio"], gain_db=kw.get("gain_db", 30.0), auto_gain=False)
    if kind == "sdrplay":
        return SdrplaySource(kw["center"], kw["rate"], auto_gain=kw.get("auto_gain", True),
                             if_gain=kw.get("if_gain", 40), rf_state=kw.get("rf_state", 0))
    if kind == "mock":
        return MockSource(kw["center"], kw["rate"])
    raise ValueError("unknown radio kind %r" % kind)


MEAS_FFT = 4096
_MEAS_WIN = None


def _measure_block(x, rate, lo, freq, bw):
    """Level (dBFS) of a channel inside a block of samples taken with the radio tuned to lo; also the power spectrum (as the logger drew it)."""
    global _MEAS_WIN
    if _MEAS_WIN is None:
        w = np.hanning(MEAS_FFT).astype(np.float32)
        _MEAS_WIN = (w, float(np.sum(w ** 2)))
    win, wp = _MEAS_WIN
    nseg = max(1, min(8, len(x) // MEAS_FFT))
    segs = np.asarray(x[len(x) - nseg * MEAS_FFT:]).reshape(nseg, MEAS_FFT) * win
    spec = np.abs(np.fft.fftshift(np.fft.fft(segs, axis=1), axes=1)) ** 2
    spec = spec.mean(axis=0) / (MEAS_FFT * wp)
    binw = rate / float(MEAS_FFT)
    centre = MEAS_FFT // 2 + int(round((freq - lo) / binw))
    half = max(int(round(bw / binw / 2)), 1)
    band = spec[max(centre - half, 0): centre + half + 1]
    level = 10.0 * math.log10(float(band.sum()) + 1e-20)
    return level, spec.astype(np.float32)


MEAS_OFFSET = 200_000          # a channel that needs a retune is put this far from the centre, away from the dongle's own spike


def _worker_measure(src, lastx, n, freq, bw):
    """Read a channel from what the live view is already hearing. Inside the view: no retune. Outside it: one short retune and back."""
    rate, lo = int(src.rate), float(src.center)
    inside = lastx is not None and abs(freq - lo) + bw / 2.0 <= rate * 0.40      # (the dongle's own centre spike is already taken out of what the live view hears)
    if inside:
        lv, spec = _measure_block(lastx, rate, lo, freq, bw)
        return {"level": lv, "spec": spec, "lo": lo, "rate": rate, "retuned": False}
    off = min(MEAS_OFFSET, max(freq - 1000.0, 0.0))
    src.set_center(freq - off)
    nn = n or 65536
    src.read(nn)                                   # samples still on their way from the old frequency are thrown away
    src.read(nn)
    x = src.read(nn)
    lv, spec = _measure_block(x, rate, freq - off, freq, bw)
    src.set_center(lo)                             # back to what the live view shows
    src.read(nn)
    return {"level": lv, "spec": spec, "lo": freq - off, "rate": rate, "retuned": True}


def _worker_state(src):
    return {"name": getattr(src, "name", ""), "rate": getattr(src, "rate", 0),
            "center": getattr(src, "center", 0.0), "direct": getattr(src, "_direct", 0)}


def _worker_main(conn, kind, kw):
    """Runs in the helper process: owns the radio, answers commands, and streams blocks while a block size is set."""
    try:
        import faulthandler
        faulthandler.enable(file=open(os.path.join(L.log_dir(), "crash_trace_helper_%s.txt" % kind), "a"), all_threads=True)
    except Exception:
        pass
    try:
        with open(_pid_file(kw.get("radio") or kind), "w") as f:
            f.write("%d %d" % (os.getpid(), os.getppid()))        # this helper, and the program that made it
    except Exception:
        pass
    try:
        import multiprocessing as _mp
        parent = _mp.parent_process()
    except Exception:
        parent = None
    try:
        src = _make_source(kind, kw)
    except BaseException as e:
        try:
            conn.send(("fail", "%s" % e))
        except Exception:
            pass
        os._exit(1)
    conn.send(("up", _worker_state(src)))
    n = 0
    lastx = None
    tick = 0
    try:
        while True:
            tick += 1
            if parent is not None and tick % 10 == 0 and not parent.is_alive():
                os._exit(0)                 # the main program is gone (closed or killed): never stay behind holding the radio
            while conn.poll(0.0 if n else 0.5):
                m = conn.recv()
                if m[0] == "close":
                    try:
                        src.close()
                    except Exception:
                        pass
                    os._exit(0)             # leave without destroying the driver's objects (that is what crashes on Windows)
                _op, cid, name, a, k = m
                try:
                    if name == "block":
                        n = int(a[0])
                        res = None
                    elif name in ("set_center", "set_rate", "set_gain"):
                        res = getattr(src, name)(*a, **k)
                        lastx = None                 # what was heard before the change is no longer what the radio hears
                    elif name == "measure":
                        res = _worker_measure(src, lastx, n, float(a[0]), float(a[1]))
                    else:
                        raise ValueError("unknown command " + name)
                    conn.send(("ack", cid, True, res, _worker_state(src)))
                except Exception as e:
                    conn.send(("ack", cid, False, "%s: %s" % (type(e).__name__, e), _worker_state(src)))
            if n:
                try:
                    x = src.read(n)
                except Exception as e:
                    conn.send(("err", "%s" % e))
                    n = 0
                    continue
                lastx = x
                conn.send(("data", x))
    except (EOFError, OSError):
        os._exit(0)                         # the main program is gone


def _pid_file(tag):
    return os.path.join(L.log_dir(), "helper_%s.pid" % str(tag).replace("/", "_"))


def _pid_alive(pid):
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10).stdout.lower()
            return "python" in out
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


def kill_stale_helpers():
    """A radio helper left behind by an earlier run (the program was killed, the computer was restarted half way...) still holds its dongle.
    Each helper writes its own process number and its program's to a small file; one whose program is gone is ended here (at start-up,
    and before a new helper is made). A helper of a program that is still running is never touched."""
    import glob
    mine = {h.proc.pid for h in _HELPERS if h.proc is not None}
    for fn in glob.glob(os.path.join(L.log_dir(), "helper_*.pid")):
        try:
            parts = open(fn).read().split()
            pid, owner = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
        except Exception:
            pid, owner = 0, 0
        if pid in mine or owner == os.getpid():
            continue
        if owner and _pid_alive(owner):
            continue                                   # another copy of the program is running and owns it
        if pid and _pid_alive(pid):
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
                else:
                    os.kill(pid, 9)
                L.info("ended a radio helper left behind by an earlier run (process %d)" % pid)
            except Exception:
                pass
        try:
            os.remove(fn)
        except Exception:
            pass


_HELPERS = []                      # every radio helper process that is running (so none can be left behind holding a dongle)


def kill_helpers(tag=None):
    """Force every radio helper (or just the ones for one radio, e.g. "rtl1") to end, and wait until it has."""
    for h in list(_HELPERS):
        if tag is None or h.tag == tag:
            h._kill()
            try:
                _HELPERS.remove(h)
            except ValueError:
                pass


class ProcSource:
    """The same face as the other sources, but the radio lives in a helper process (see above)."""

    def __init__(self, kind, kw, timeout=60.0):
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        self.kind = kind
        self.tag = str(kw.get("radio") or kind)
        kill_helpers(self.tag)                         # an older helper for this same radio would still hold it
        kill_stale_helpers()
        self.conn, child = ctx.Pipe()
        self.proc = ctx.Process(target=_worker_main, args=(child, kind, kw), daemon=True, name="radio-" + kind)
        self.proc.start()
        child.close()
        _HELPERS.append(self)
        self._id = 0
        self._n = 0
        self.name, self.rate, self.center, self._direct = "", int(kw.get("rate", 0)), float(kw.get("center", 0)), 0
        end = time.time() + timeout
        while True:
            if self.conn.poll(0.2):
                try:
                    m = self.conn.recv()
                except (EOFError, OSError):
                    m = ("dead",)
                break
            if not self.proc.is_alive():
                m = ("dead",)
                break
            if time.time() > end:
                self._kill()
                raise ValueError("The radio did not start within %.0f seconds." % timeout)
        if m[0] == "fail":
            self._kill()
            raise ValueError(m[1])
        if m[0] != "up":
            self._kill()
            raise ValueError("The radio's helper program stopped while starting (the radio driver crashed). "
                             "Nothing else was affected. Unplug and re-plug the dongle, then press Start again.")
        self._state(m[1])

    def _state(self, st):
        self.name, self.rate, self.center, self._direct = st["name"], st["rate"], st["center"], st["direct"]

    def _dead(self):
        return RuntimeError("The radio's helper program stopped (the radio driver crashed). The other radios are not affected. "
                            "Press Start on this slot to try again.")

    def _recv(self, timeout):
        end = time.time() + timeout
        while True:
            try:
                if self.conn.poll(0.25):
                    return self.conn.recv()
            except (EOFError, OSError):
                raise self._dead()
            if not self.proc.is_alive():
                raise self._dead()
            if time.time() > end:
                raise RuntimeError("The radio did not answer in %.0f seconds." % timeout)

    def _call(self, name, a=(), k=None, timeout=30.0):
        self._id += 1
        cid = self._id
        try:
            self.conn.send(("cmd", cid, name, a, k or {}))
        except (OSError, ValueError):
            raise self._dead()
        while True:
            m = self._recv(timeout)
            if m[0] == "ack" and m[1] == cid:
                self._state(m[4])
                if not m[2]:
                    raise RuntimeError(m[3])
                return m[3]
            # blocks sent before the command took effect are from before the change: dropped

    def read(self, n):
        if n != self._n:
            self._call("block", (int(n),))
            self._n = n
        while True:
            m = self._recv(10.0)
            if m[0] == "data":
                return m[1]
            if m[0] == "err":
                raise RuntimeError(m[1])

    def set_center(self, hz):
        self._call("set_center", (hz,))

    def set_rate(self, rate):
        self._call("set_rate", (rate,))

    def measure(self, freq_hz, bw_hz):
        """One channel's level from what this radio is hearing (see _worker_measure)."""
        return self._call("measure", (float(freq_hz), float(bw_hz)), timeout=20.0)

    def set_gain(self, **kw):
        self._call("set_gain", (), kw)

    def _kill(self):
        try:
            if self.proc.is_alive():
                self.proc.terminate()
                self.proc.join(2.0)
            if self.proc.is_alive() and hasattr(self.proc, "kill"):
                self.proc.kill()
                self.proc.join(2.0)
        except Exception:
            pass
        try:
            _HELPERS.remove(self)
        except ValueError:
            pass

    def close(self):
        try:
            self.conn.send(("close",))
        except Exception:
            pass
        end = time.time() + 3.0
        while time.time() < end and self.proc.is_alive():      # keep emptying the pipe: a helper stuck sending a block cannot hear "close"
            try:
                if self.conn.poll(0.05):
                    self.conn.recv()
            except Exception:
                break
        self._kill()
        try:
            self.conn.close()
        except Exception:
            pass


# ----------------------------------------------------------------------------
# Receiver (mixer -> decimate -> filter -> demodulate)
# ----------------------------------------------------------------------------
def _half_decimate(x, state):
    """Low-pass with [1 4 6 4 1]/16 and keep every second sample. Block length must be even."""
    xx = np.concatenate((state, x))
    n = xx.size
    y = (xx[0:n - 4] + 4 * xx[1:n - 3] + 6 * xx[2:n - 2] + 4 * xx[3:n - 1] + xx[4:n]) * (1.0 / 16.0)
    return y[::2], xx[-4:]


def _design(mode, bw, block):
    """Channel filter at AUDIO_RATE. Returns (complex taps FFT, ntaps, fft size, shift_hz)."""
    bw = float(max(bw, 50.0))
    shift = 0.0
    if mode in ("AM", "SAM", "NFM"):
        lo, hi = -bw / 2, bw / 2
    elif mode == "USB":
        lo, hi = 250.0, 250.0 + bw
    elif mode == "LSB":
        lo, hi = -(250.0 + bw), -250.0
    else:                                   # CW: filter around the carrier, then shift to a pitch
        lo, hi = -bw / 2, bw / 2
        shift = CW_PITCH
    cutoff, fc = (hi - lo) / 2.0, (hi + lo) / 2.0
    trans = max(0.3 * bw, 120.0)
    ntaps = int(3.6 * AUDIO_RATE / trans) | 1
    ntaps = min(max(ntaps, 63), 4001)
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    h = np.kaiser(ntaps, 6.0) * np.sinc(2.0 * cutoff / AUDIO_RATE * n) * (2.0 * cutoff / AUDIO_RATE)
    h = h * np.exp(2j * np.pi * fc * n / AUDIO_RATE)
    m = 1
    while m < block + ntaps:
        m *= 2
    return np.fft.fft(h, m).astype(np.complex64), ntaps, m, shift


class _Reader:
    """Reads blocks from the radio in a thread of its own, while the main loop works on the block before.
    Without it the loop reads (about 30 ms), then works (about 10 ms), and a block of 40 ms of radio takes longer than 40 ms:
    the radio's own buffer overflows and the sound has small gaps. Changes to the radio (tuning, speed, gain) wait for the read in progress."""
    MAXQ = 6                                         # blocks waiting (0.24 s); older ones are dropped, so the sound stays close to live

    def __init__(self, src, nblock):
        self.src, self.n = src, nblock
        self.q = collections.deque()
        self.cv = threading.Condition()
        self.io = threading.Lock()                   # held while the radio is read or changed
        self.want = 0                                # a change is waiting for the radio
        self.run = True
        self.err = None
        self.drops = 0
        self.th = threading.Thread(target=self._work, name="live-read", daemon=True)
        self.th.start()

    def _work(self):
        try:
            while self.run:
                if self.want:
                    time.sleep(0.002)
                    continue
                with self.io:
                    if not self.run:
                        break
                    x = self.src.read(self.n)
                with self.cv:
                    self.q.append(x)
                    while len(self.q) > self.MAXQ:
                        self.q.popleft()
                        self.drops += 1
                    self.cv.notify()
        except Exception as e:
            with self.cv:
                self.err = e
                self.cv.notify()

    def get(self, timeout=5.0):
        end = time.time() + timeout
        with self.cv:
            while not self.q:
                if self.err is not None:
                    raise self.err
                left = end - time.time()
                if left <= 0:
                    raise RuntimeError("The radio stopped sending data (no samples for %.0f s). Was it unplugged?" % timeout)
                self.cv.wait(min(left, 0.5))
            return self.q.popleft()

    def change(self, fn, *a, **k):
        """Run fn (a change to the radio) when no read is in progress; blocks already waiting are thrown away (they are from before the change)."""
        self.want += 1
        try:
            with self.io:
                r = fn(*a, **k)
        finally:
            self.want -= 1
        with self.cv:
            self.q.clear()
        return r

    def set_block(self, n):
        self.n = n

    def stop(self):
        self.run = False
        self.th.join(timeout=6.0)


# ----------------------------------------------------------------------------
# Dongle gain helpers (2.0.0t): watch the raw level, the program's own Auto gain, and the Find best gain sweep
# ----------------------------------------------------------------------------
GAIN_MAX = 49
SWEEP_GAINS = (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 49)


def raw_level(x):
    """(peak, clipped) of a block of raw samples: the largest swing (1.0 = the dongle's full scale) and the share of samples at the very top."""
    re, im = np.abs(x.real), np.abs(x.imag)
    return float(max(re.max(), im.max())), float(((re >= 0.98) | (im >= 0.98)).mean())


def auto_gain_step(peak, g, clip=0.0):
    """The program's Auto gain: back off fast when the dongle overloads, a little when it is close, creep up when the signal is small."""
    if peak >= 0.95 or clip >= 0.0005:
        return max(0.0, g - 4.0)
    if peak >= 0.80:
        return max(0.0, g - 1.0)
    if peak < 0.25:
        return min(float(GAIN_MAX), g + 1.0)
    return g


def gain_advice(peak, clip, gain):
    """One plain sentence about the gain, from the raw level. Returns (state, text): state is 'bad', 'warn', 'ok' or 'low'."""
    if peak >= 0.95 or clip >= 0.0005:
        return "bad", "Overload: the dongle is being driven too hard, which makes distortion and ghost signals. Lower the gain, or press Find best gain."
    if peak >= 0.80:
        return "warn", "Close to overload. A strong signal could distort. Lower the gain a little if it sounds harsh."
    if peak < 0.12 and gain < GAIN_MAX:
        return "low", "Signals are small. Raise the gain a little, or press Find best gain."
    return "ok", "Gain looks good."


DIRECT_TEXT = ("HF direct sampling: on this band the dongle bypasses its tuner, so the gain slider has no effect here (the dongle has no gain control for "
               "HF). For weak HF signals use an antenna preamplifier or an upconverter.")


def best_gain(table):
    """table: (gain, peak, clip) for each gain tried. The highest gain that does not overload (peak under 60%, no clipping); 0 if none."""
    good = [g for g, pk, cl in table if pk < 0.60 and cl < 0.0002]
    return int(max(good)) if good else 0


class Receiver:
    """Turns a block of radio samples into audio. Keeps its filter memory between blocks."""

    def __init__(self, rate):
        self.set_rate(rate)
        self.mode, self.bw = "AM", 6000.0
        self._design_key = None
        self.mix_phase = 0.0
        self.cw_phase = 0.0
        self.prev_fm = np.complex64(0)
        self.sam_tail = None        # SAM: carrier-tracking filter memory
        self.wfm_tail = None        # wide FM: audio filter memory
        self.wfm_prev = np.complex64(0)
        self.dc = 0.0
        from hl2_audio import Leveller
        self.lev = Leveller(AUDIO_RATE, 1.2e-5)       # the sound's AGC (shared with the ANAN / Hermes sound, 2.0.0m)
        self.smeter = -120.0

    def set_rate(self, rate):
        self.rate = int(rate)
        self.nstages = int(round(math.log2(self.rate / AUDIO_RATE)))
        self.states = [np.zeros(4, np.complex64) for _ in range(self.nstages)]
        self.tail = None
        self._design_key = None

    def process(self, x, off_hz, mode, bw, squelch_db):
        n = x.size
        # 1) shift the wanted signal down to 0 Hz
        w = -2 * np.pi * off_hz / self.rate
        ph = self.mix_phase + w * np.arange(n)
        self.mix_phase = (self.mix_phase + w * n) % (2 * np.pi)
        y = x * np.exp(1j * ph).astype(np.complex64)
        # 2) bring the sample rate down to AUDIO_RATE
        wide = (mode == "WFM")                     # broadcast FM needs a wider picture (250,000 samples/s) than the other modes
        nst = max(self.nstages - 2, 0) if wide else self.nstages
        for i in range(nst):
            y, self.states[i] = _half_decimate(y, self.states[i])
        L = y.size
        if wide:
            a, p = self._wfm(y)
            db = 10.0 * math.log10(p)
            self.smeter = db if self.smeter < -119 else 0.6 * self.smeter + 0.4 * db
            return self._finish(a.astype(np.float32), p, squelch_db)
        # 3) sharp channel filter for the chosen mode and bandwidth
        key = (mode, round(float(bw)), L)
        if key != self._design_key:
            self.H, self.ntaps, self.M, self.shift = _design(mode, bw, L)
            self._design_key = key
            self.tail = np.zeros(self.ntaps - 1, np.complex64)
        buf = np.concatenate((self.tail, y))
        yf = np.fft.ifft(np.fft.fft(buf, self.M) * self.H)[self.ntaps - 1: self.ntaps - 1 + L].astype(np.complex64)
        self.tail = buf[-(self.ntaps - 1):]
        # signal strength inside the filter, in dB relative to full scale
        p = float(np.mean(np.abs(yf) ** 2)) + 1e-20
        db = 10.0 * math.log10(p)
        self.smeter = db if self.smeter < -119 else 0.6 * self.smeter + 0.4 * db
        # 4) demodulate
        if mode == "SAM":
            # synchronous AM: a narrow filter picks out the carrier, and the signal is
            # multiplied by the carrier's phase. Selective fading and tuning errors then
            # distort the sound far less than in plain AM.
            K = 400
            ker = np.exp(-np.arange(K) / 80.0).astype(np.float32)
            ker /= ker.sum()
            if self.sam_tail is None or self.sam_tail.size != K - 1:
                self.sam_tail = np.zeros(K - 1, np.complex64)
                self.sam_tail[:] = yf[:K - 1].mean() if yf.size >= K - 1 else 0
            buf = np.concatenate((self.sam_tail, yf))
            self.sam_tail = buf[-(K - 1):]
            car = np.convolve(buf, ker, mode="valid")[:L]
            car = car / (np.abs(car) + 1e-12)
            a = (yf * np.conj(car)).real
            m = float(a.mean())
            dc0 = self.dc if self.dc else m
            self.dc = dc0 + 0.25 * (m - dc0)
            a = a - np.linspace(dc0, self.dc, L, dtype=np.float32)
        elif mode == "AM":
            a = np.abs(yf)
            m = float(a.mean())
            dc0 = self.dc if self.dc else m
            self.dc = dc0 + 0.25 * (m - dc0)             # follows the carrier level, ramped to avoid clicks
            a = a - np.linspace(dc0, self.dc, L, dtype=np.float32)
        elif mode == "NFM":
            z = np.concatenate(([self.prev_fm], yf))
            self.prev_fm = yf[-1]
            a = np.angle(z[1:] * np.conj(z[:-1])).astype(np.float32)
            a *= AUDIO_RATE / (2 * np.pi * max(bw / 4.0, 1000.0))
        elif mode == "CW":
            wc = 2 * np.pi * self.shift / AUDIO_RATE
            pc = self.cw_phase + wc * np.arange(L)
            self.cw_phase = (self.cw_phase + wc * L) % (2 * np.pi)
            a = (yf * np.exp(1j * pc)).real
        else:                                  # USB / LSB
            a = yf.real
        a = a.astype(np.float32)
        return self._finish(a, p, squelch_db)

    def _wfm(self, y):
        """Broadcast (wide) FM at 250,000 samples/s: demodulate, 15 kHz audio filter, 75 us de-emphasis, down to AUDIO_RATE."""
        n = y.size
        z = np.concatenate(([self.wfm_prev], y))
        self.wfm_prev = y[-1]
        p = float(np.mean(np.abs(y) ** 2)) + 1e-20
        a = np.angle(z[1:] * np.conj(z[:-1])).astype(np.float32)
        a *= 250_000.0 / (2 * np.pi * 75_000.0)
        fs = 250_000.0
        taps = 63
        k = np.arange(taps) - (taps - 1) / 2.0
        lp = np.sinc(2 * 15_000.0 / fs * k) * np.hanning(taps)
        lp /= lp.sum()
        de = np.exp(-np.arange(160) / (fs * 75e-6))
        de /= de.sum()
        h = np.convolve(de, lp).astype(np.float32)
        if self.wfm_tail is None or self.wfm_tail.size != h.size - 1:
            self.wfm_tail = np.zeros(h.size - 1, np.float32)
        buf = np.concatenate((self.wfm_tail, a))
        self.wfm_tail = buf[-(h.size - 1):]
        f = np.convolve(buf, h, mode="valid")[:n]
        ratio = int(round(fs / AUDIO_RATE))
        return f[::ratio], p

    def _finish(self, a, p, squelch_db):
        L = a.size
        # 5) squelch, then automatic audio level (AGC)
        if squelch_db > -119 and self.smeter < squelch_db:
            return np.zeros(L, np.int16), p
        tune = C.audio_tune()      # fast attack (the sound is delayed 2 ms so the gain is ready), a hold, then a slow recovery
        y = self.lev.apply(a, "medium", tune["agc_recovery"], tune["agc_strength_db"], 0.35)
        out = np.tanh(y * 0.9) / 0.9 * 0.85       # soft limiter: a loud burst is rounded off, not clipped
        return (out * 32000).astype(np.int16), p


# ----------------------------------------------------------------------------
# The panadapter itself (runs in its own thread)
# ----------------------------------------------------------------------------
DEFAULTS = {"center": 7_150_000.0, "rate": 2_000_000, "tune": 7_150_000.0, "mode": "AM", "bw": 6000.0,
            "squelch": -120.0, "auto_gain": False, "if_gain": 40, "rf_state": 0, "radio": "sdrplay", "gain_db": 30.0}
RTL_MAX_RATE = 2_000_000          # an RTL-SDR dongle cannot stream faster than about 2.4 MS/s


def rtl_rate(rate):
    """The sample rates a dongle really accepts are about 0.25 MS/s or 0.9 to 3.2 MS/s (not 500,000). Pick the nearest of the three that
    also divide evenly into the sound rate: 250,000, 1,000,000 or 2,000,000."""
    r = int(rate)
    return 250_000 if r <= 250_000 else (1_000_000 if r <= 1_000_000 else RTL_MAX_RATE)


# ----------------------------------------------------------------------------
# Audio recorder: saves what you hear as a small, universal WAV file
# (8,000 samples a second, 8-bit mu-law = about 29 MB per hour, plays in every
# browser, QuickTime, Windows Media Player, VLC, phones...). Good for voice and CW.
# ----------------------------------------------------------------------------
REC_RATE = 8000
REC_MAX_S = 4 * 3600
REC_HEADER = 58


def _ulaw_encode(x):
    x = np.clip(np.round(x), -32767, 32767).astype(np.int32)
    sign = np.where(x < 0, 0x80, 0).astype(np.int32)
    mag = np.minimum(np.abs(x), 32635) + 132
    ex = np.floor(np.log2(mag)).astype(np.int32) - 7
    man = (mag >> (ex + 3)) & 0x0F
    return ((~(sign | (ex << 4) | man)) & 0xFF).astype(np.uint8)


def _ulaw_decode(b):
    b = (~np.asarray(b, np.uint8)).astype(np.int32) & 0xFF
    sign = b & 0x80
    ex = (b >> 4) & 7
    man = b & 15
    mag = (((man << 3) + 0x84) << ex) - 0x84
    return np.where(sign != 0, -mag, mag).astype(np.int32)


class Recorder:
    def __init__(self):
        self.lock = threading.Lock()
        self.f = None
        self.path = ""
        self.t0 = 0.0
        self.n = 0
        taps = 255
        fc = 3600.0 / AUDIO_RATE
        k = np.arange(taps) - (taps - 1) / 2.0
        h = np.sinc(2 * fc * k) * np.kaiser(taps, 8.0)
        self.h = (h / np.sum(h)).astype(np.float32)
        self.step = AUDIO_RATE / float(REC_RATE)

    def active(self):
        return self.f is not None

    def status(self):
        with self.lock:
            if self.f is None:
                return {"on": False}
            return {"on": True, "file": os.path.basename(self.path), "seconds": round(self.n / float(REC_RATE), 1)}

    def start(self, path):
        with self.lock:
            if self.f is not None:
                raise ValueError("Already recording.")
            self.f = open(path, "wb")
            self.path = path
            self.n = 0
            self.t0 = time.time()
            self.tail = np.zeros(len(self.h) - 1, np.float32)
            self.pos = 0.0
            self._header()

    def _header(self):
        n = self.n
        hd = b"RIFF" + (REC_HEADER - 8 + n).to_bytes(4, "little") + b"WAVE"
        hd += b"fmt " + (18).to_bytes(4, "little") + (7).to_bytes(2, "little") + (1).to_bytes(2, "little")
        hd += REC_RATE.to_bytes(4, "little") + REC_RATE.to_bytes(4, "little")
        hd += (1).to_bytes(2, "little") + (8).to_bytes(2, "little") + (0).to_bytes(2, "little")
        hd += b"fact" + (4).to_bytes(4, "little") + n.to_bytes(4, "little")
        hd += b"data" + n.to_bytes(4, "little")
        pos = self.f.tell()
        self.f.seek(0)
        self.f.write(hd)
        self.f.seek(pos)

    def feed(self, audio):
        if self.f is None:
            return
        with self.lock:
            if self.f is None:
                return
            x = np.concatenate((self.tail, audio.astype(np.float32)))
            y = np.convolve(x, self.h, "valid")
            self.tail = x[-(len(self.h) - 1):]
            n = max(0, int(math.ceil((len(y) - 1 - self.pos) / self.step)))
            if n:
                idx = self.pos + np.arange(n) * self.step
                i0 = idx.astype(np.int64)
                fr = (idx - i0).astype(np.float32)
                out = y[i0] * (1 - fr) + y[np.minimum(i0 + 1, len(y) - 1)] * fr
                self.f.write(_ulaw_encode(out).tobytes())
                self.n += n
            self.pos = self.pos + n * self.step - len(y)
            if self.n // REC_RATE != (self.n - n) // REC_RATE:     # keep the header valid about once a second
                self._header()
                self.f.flush()
            if self.n >= REC_MAX_S * REC_RATE:
                self._close()

    def _close(self):
        try:
            self._header()
            self.f.close()
        except Exception:
            pass
        self.f = None

    def stop(self):
        with self.lock:
            if self.f is None:
                return None
            name, secs = os.path.basename(self.path), self.n / float(REC_RATE)
            self._close()
            return {"file": name, "seconds": round(secs, 1)}


REC = Recorder()


class Panadapter:
    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.src = None
        self.running = False
        self.error = ""
        self.params = dict(DEFAULTS)
        self.practice = False
        self.seq = 0
        self.frame = None
        self.audio = collections.deque(maxlen=40)       # (seq, bytes)
        self.aseq = 0
        self.last_poll = time.time()
        self.name = ""
        self._pending = set()
        self._auto_g = None                # the gain the program's Auto has chosen (a dongle only)
        self._find = None                  # a Find best gain request waiting for the worker
        self.adv = {}

    # ---- control from the web server
    def start(self, params, practice):
        if self.running:
            self.stop()
        p = dict(DEFAULTS)
        p.update(self._clean(params))
        if p["radio"] != "sdrplay":
            p["rate"] = rtl_rate(p["rate"])
        self.practice = bool(practice)
        self.error = ""
        if practice:
            src = MockSource(p["center"], p["rate"])
        else:
            try:
                if p["radio"] != "sdrplay":
                    kw = dict(center=p["center"], rate=p["rate"], radio=p["radio"], gain_db=p["gain_db"])        # Auto is done by the program (see auto_gain_step)
                    src = RtlSource(auto_gain=False, **kw) if NO_HELPER else ProcSource("rtl", kw)
                else:
                    kw = dict(center=p["center"], rate=p["rate"], auto_gain=p["auto_gain"], if_gain=p["if_gain"], rf_state=p["rf_state"])
                    src = SdrplaySource(**kw) if NO_HELPER else ProcSource("sdrplay", kw)
            except Exception as e:
                L.warn("the panadapter could not open the radio: %s" % e)
                raise
        with self.lock:
            self.params = p
            self.src = src
            self.name = getattr(src, "name", "")
            self.running = True
            self.seq = 0
            self.aseq = 0
            self.frame = None
            self.audio.clear()
            self._pending = set()
            self.last_poll = time.time()
        self.thread = threading.Thread(target=self._loop, name="panadapter", daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        t = self.thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=4)
        self.thread = None
        sr = self.src
        if sr is not None and hasattr(sr, "_kill"):      # the loop did not finish in time: end the helper anyway, so the dongle is free
            sr._kill()

    def set(self, params):
        c = self._clean(params)
        with self.lock:
            for k, v in c.items():
                if k == "rate" and self.params.get("radio", "sdrplay") != "sdrplay":
                    v = rtl_rate(v)
                if k == "radio":
                    continue                                    # the radio is chosen when the view starts
                if self.params.get(k) != v:
                    self.params[k] = v
                    if k in ("center", "rate", "auto_gain", "if_gain", "rf_state", "gain_db"):
                        self._pending.add(k)

    def _clean(self, b):
        o = {}
        try:
            if "center" in b:
                o["center"] = float(min(max(float(b["center"]), 10_000.0), 2_000_000_000.0))
            if "rate" in b:
                r = int(b["rate"])
                o["rate"] = r if r in SPANS else 2_000_000
            if "tune" in b:
                o["tune"] = float(b["tune"])
            if "mode" in b:
                m = str(b["mode"]).upper()
                if m not in MODES:
                    raise ValueError("Unknown mode.")
                o["mode"] = m
            if "bw" in b:
                o["bw"] = float(min(max(float(b["bw"]), 50.0), 300_000.0))
            if "squelch" in b:
                o["squelch"] = float(min(max(float(b["squelch"]), -120.0), 0.0))
            if "radio" in b:
                r = str(b["radio"])
                o["radio"] = r if (r == "sdrplay" or r in C.RTL_IDS) else "sdrplay"
            if "gain_db" in b:
                o["gain_db"] = float(min(max(float(b["gain_db"]), 0.0), 50.0))
            if "auto_gain" in b:
                o["auto_gain"] = bool(b["auto_gain"])
            if "if_gain" in b:
                o["if_gain"] = int(min(max(int(b["if_gain"]), 20), 59))
            if "rf_state" in b:
                o["rf_state"] = int(min(max(int(b["rf_state"]), 0), 27))
        except (TypeError, ValueError) as e:
            raise ValueError("Bad panadapter setting: %s" % e)
        return o

    # ---- data for the browser
    def measure(self, freq_hz, bw_hz):
        """3.0.0d: a reading for the logger, taken from the radio this live view already owns (it never opens the radio itself)."""
        rd, src = getattr(self, "rd", None), self.src
        if not self.running or rd is None or not hasattr(src, "measure"):
            raise RuntimeError("The live view for this radio is not running.")
        self.last_poll = time.time()
        self.measures = getattr(self, "measures", 0) + 1          # how many readings the logger has asked for (shown in the frame, for checking)
        rd.want += 1
        try:
            with rd.io:
                return src.measure(freq_hz, bw_hz)
        finally:
            rd.want -= 1

    def get_frame(self, after=-1):
        self.last_poll = time.time()
        with self.lock:
            f = self.frame
            base = {"ok": True, "running": self.running, "error": self.error, "practice": self.practice,
                    "radio": self.name, "measures": getattr(self, "measures", 0)}
            if f is None or f["seq"] == after:
                base["same"] = True
                base["seq"] = after if f is None else f["seq"]
                return base
            out = dict(base)
            out.update(f)
            return out

    def get_audio(self, after=0):
        self.last_poll = time.time()
        with self.lock:
            chunks = [b for s, b in self.audio if s > after]
            last = self.aseq
        chunks = chunks[-15:]                   # never send more than 0.6 s (stay close to live)
        return b"".join(chunks), last

    # ---- Find best gain (2.0.0t)
    def find_gain(self, timeout=30.0):
        """Tries the dongle's gain from low to high, looks at the raw level at each, and sets the highest gain that does not overload.
        Returns {"gain", "table": [[gain, peak %, clipped %], ...], "text"}. Takes a few seconds; the picture pauses meanwhile."""
        if not self.running or not _is_rtl(self.src):
            raise ValueError("Start the live view of this dongle first (give its slot a frequency), then press Find best gain.")
        if getattr(self.src, "_direct", 0) == 2:
            raise ValueError("This band (below 24 MHz) is heard by direct sampling, which bypasses the dongle's tuner, so the gain has no effect and there is "
                             "nothing to find. For weak HF signals use an antenna preamplifier or an upconverter.")
        ev = threading.Event()
        req = {"ev": ev, "res": None, "err": ""}
        self._find = req
        if not ev.wait(timeout):
            self._find = None
            raise ValueError("The live view did not answer in time. Try again.")
        if req["err"]:
            raise ValueError(req["err"])
        return req["res"]

    def _do_find(self, rd, src):
        req, table = self._find, []
        try:
            for g in SWEEP_GAINS:
                rd.change(lambda g=g: src.set_gain(auto_gain=False, gain_db=float(g)))
                for _ in range(2):
                    rd.get()
                pk = cl = 0.0
                for _ in range(4):
                    a, b = raw_level(rd.get())
                    pk, cl = max(pk, a), max(cl, b)
                table.append((g, pk, cl))
            best = best_gain(table)
            with self.lock:
                self.params["gain_db"], self.params["auto_gain"] = float(best), False
            self._auto_g = None
            rd.change(lambda: src.set_gain(auto_gain=False, gain_db=float(best)))
            pk_best = next((pk for g, pk, cl in table if g == best), 0.0)
            txt = ("Best gain: %d dB. At this gain the strongest signal reaches %.0f%% of the dongle's full scale, so there is room to spare. "
                   "Above it the dongle would start to overload." % (best, 100 * pk_best))
            if table and table[-1][1] < 0.60 and best == GAIN_MAX:
                txt = "No strong signals here, so even the highest gain (%d dB) is safe. Gain set to %d dB." % (GAIN_MAX, best)
            if best == 0 and not any(pk < 0.60 for g, pk, cl in table):
                txt = "The dongle overloads even at the lowest gain: a very strong signal is nearby. The gain is set to 0 dB."
            req["res"] = {"gain": best, "table": [[g, round(100 * pk), round(100 * cl, 2)] for g, pk, cl in table], "text": txt}
            L.info("live view [%s]: Find best gain chose %d dB" % (self.params.get("radio", "?"), best))
        except Exception as e:
            req["err"] = "Find best gain failed: %s" % e
        finally:
            self._find = None
            req["ev"].set()

    # ---- the worker
    def _loop(self):
        src = self.src
        rate = self.params["rate"]
        rx = Receiver(rate)
        win = np.hanning(FFT_N).astype(np.float32)
        win_pow = float(np.sum(win ** 2))
        avg = None
        nblock = int(rate * BLOCK_S)
        discard = 2
        stat = {"t0": time.time(), "n": 0, "read": 0.0, "work": 0.0}      # a status line in the log every 10 s (frames per second, time spent reading and working)
        L.info("live view [%s] started: %.4f MHz, %d samples/s" % (self.params.get("radio", "sdrplay"), self.params["center"] / 1e6, rate))
        awin = np.hanning(AUDIO_NFFT).astype(np.float32)
        abuf = np.zeros(AUDIO_NFFT, np.float32)
        rd = _Reader(src, nblock)
        self.rd = rd
        soft = _is_rtl(src)                 # a dongle: the program watches the raw level, and does the Auto gain itself
        lvwin, since = [], 0
        self._auto_g = float(self.params.get("gain_db", 30.0)) if (soft and self.params.get("auto_gain")) else None
        try:
            while self.running:
                if time.time() - self.last_poll > IDLE_STOP_S:
                    L.info("live view [%s] stopped: the page stopped asking for pictures for %d s" % (self.params.get("radio", "sdrplay"), IDLE_STOP_S))
                    break
                with self.lock:
                    p = dict(self.params)
                    pend, self._pending = self._pending, set()
                if "rate" in pend:
                    nblock = int(p["rate"] * BLOCK_S)
                    rd.change(lambda: (src.set_rate(p["rate"]), rd.set_block(nblock)))
                    rate = p["rate"]
                    rx.set_rate(rate)
                    avg = None
                    discard = 3
                if "center" in pend:
                    rd.change(src.set_center, p["center"])
                    discard = 3
                if self._find is not None:
                    self._do_find(rd, src)
                    discard = 3
                    continue
                if pend & {"auto_gain", "if_gain", "rf_state", "gain_db"}:
                    if soft:
                        if p["auto_gain"]:
                            if self._auto_g is None or "auto_gain" in pend:
                                self._auto_g = float(p["gain_db"])          # Auto starts from where the slider is
                            g0 = self._auto_g
                        else:
                            self._auto_g, g0 = None, float(p["gain_db"])
                        rd.change(lambda: src.set_gain(auto_gain=False, gain_db=g0))
                        lvwin, since, discard = [], 0, 2
                    else:
                        rd.change(lambda: src.set_gain(auto_gain=p["auto_gain"], if_gain=p["if_gain"], rf_state=p["rf_state"], gain_db=p["gain_db"]))
                _t1 = time.time()
                x = rd.get()
                _t2 = time.time()
                stat["read"] += _t2 - _t1
                if discard > 0:
                    discard -= 1
                    continue
                if soft and getattr(src, "_direct", 0) == 2:
                    _pk, _cl = raw_level(x)                      # HF: the tuner is bypassed, so gain does nothing: do not chase it
                    _g = self._auto_g if self._auto_g is not None else float(p.get("gain_db", 0))
                    self.adv = {"gain": round(_g, 1), "auto": False, "peak": round(_pk, 2), "clip": round(_cl, 4), "state": "info", "text": DIRECT_TEXT, "direct": True}
                    stat["gain"] = _g
                elif soft:
                    _pk, _cl = raw_level(x)
                    lvwin.append((_pk, _cl))
                    lvwin = lvwin[-12:]
                    since += 1
                    _wpk, _wcl = max(a for a, b in lvwin), max(b for a, b in lvwin)
                    if self._auto_g is not None and since >= 12 and len(lvwin) >= 12:
                        ng = auto_gain_step(_wpk, self._auto_g, _wcl)
                        since = 0
                        if ng != self._auto_g:
                            self._auto_g = ng
                            rd.change(lambda: src.set_gain(auto_gain=False, gain_db=ng))
                            lvwin, discard = [], 2
                    _g = self._auto_g if self._auto_g is not None else float(p.get("gain_db", 0))
                    _st, _tx = gain_advice(_wpk, _wcl, _g)
                    self.adv = {"gain": round(_g, 1), "auto": self._auto_g is not None, "peak": round(_wpk, 2), "clip": round(_wcl, 4), "state": _st, "text": _tx}
                    stat["gain"] = _g
                # ---- spectrum
                nseg = x.size // FFT_N
                step = max(1, nseg // 12)
                segs = x[: nseg * FFT_N].reshape(nseg, FFT_N)[::step] * win
                spec = (np.abs(np.fft.fftshift(np.fft.fft(segs, axis=1), axes=1)) ** 2).mean(axis=0)
                spec = spec / (FFT_N * win_pow)
                avg = spec if avg is None else 0.55 * avg + 0.45 * spec
                db = 10.0 * np.log10(avg + 1e-12)
                # ---- receiver
                off = p["tune"] - p["center"]
                if abs(off) < 0.47 * rate:
                    audio, _pw = rx.process(x, off, p["mode"], p["bw"], p["squelch"])
                else:
                    audio = np.zeros(nblock // (rate // AUDIO_RATE), np.int16)
                    rx.smeter = -120.0
                # ---- audio spectrum (what you hear)
                a = audio.astype(np.float32) / 32000.0
                abuf = np.concatenate((abuf, a))[-AUDIO_NFFT:]
                aspec = np.abs(np.fft.rfft(abuf * awin)) ** 2 / (AUDIO_NFFT * float(np.sum(awin ** 2)))
                adb = 10.0 * np.log10(aspec[:AUDIO_BINS] + 1e-10)
                stat["pk"] = float(np.argmax(aspec[2:]) + 2) * AUDIO_RATE / float(AUDIO_NFFT)     # strongest tone in the sound, for the log
                stat["pkshare"] = float(aspec[2:].max() / (aspec[2:].sum() + 1e-20))
                stat["mode"], stat["off"], stat["sm"] = p["mode"], off, rx.smeter
                stat["sq"], stat["ag"] = p["squelch"], p.get("auto_gain", False)
                if not soft:
                    stat["gain"] = p.get("gain_db", 0)
                with self.lock:
                    self.seq += 1
                    self.aseq += 1
                    self.frame = {
                        "seq": self.seq,
                        "center": p["center"], "rate": rate, "tune": p["tune"],
                        "mode": p["mode"], "bw": p["bw"],
                        "db_lo": DB_LO, "db_hi": DB_HI,
                        "spec": base64.b64encode(_dbfs_to_byte(db).tobytes()).decode(),
                        "aspec": base64.b64encode(np.clip((adb + 100) * 2.5, 0, 255).astype(np.uint8).tobytes()).decode(),
                        "smeter": round(float(rx.smeter), 1),
                        "audio_rate": AUDIO_RATE,
                    }
                    if soft:
                        self.frame["adv"] = dict(self.adv)
                    self.audio.append((self.aseq, audio.tobytes()))
                if REC.owner is self:
                    REC.feed(audio)
                stat["n"] += 1
                stat["work"] += time.time() - _t2
                if time.time() - stat["t0"] >= 10.0:
                    el = time.time() - stat["t0"]
                    behind = stat["n"] / el < 22.0 or rd.drops > 0
                    if not (behind or time.time() - stat.get("lastlog", 0.0) >= 300.0):      # a status line every 5 minutes, or at once when the picture falls behind
                        rd.drops = 0
                        stat.update(t0=time.time(), n=0, read=0.0, work=0.0)
                        continue
                    stat["lastlog"] = time.time()
                    L.info("live view [%s]: %.1f pictures/s, reading %.0f ms and processing %.0f ms per picture (a picture is %.0f ms of radio); %d blocks dropped because the computer was too slow" % (
                        self.params.get("radio", "sdrplay"), stat["n"] / el, 1000 * stat["read"] / max(1, stat["n"]), 1000 * stat["work"] / max(1, stat["n"]), 1000 * BLOCK_S, rd.drops))
                    rd.drops = 0
                    L.info("live view [%s] sound: mode %s, %.1f kHz from the centre, signal %.0f dB, strongest tone %.0f Hz (%.0f%% of the sound); squelch %s, gain %.0f dB%s" % (
                        self.params.get("radio", "sdrplay"), stat.get("mode"), stat.get("off", 0) / 1e3, stat.get("sm", 0), stat.get("pk", 0), 100 * stat.get("pkshare", 0),
                        "off" if stat.get("sq", -120) <= -119 else "%.0f dB" % stat.get("sq", 0), stat.get("gain", 0), " (automatic)" if stat.get("ag") else ""))
                    stat.update(t0=time.time(), n=0, read=0.0, work=0.0)
        except Exception as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            L.error("the panadapter stopped", e)
            print("Panadapter stopped:", self.error, file=sys.stderr)
        finally:
            self.running = False
            if REC.owner is self:
                REC.stop()
            try:
                rd.stop()
            except Exception:
                pass
            try:
                src.close()
            except Exception:
                pass
            self.src = None


PAN = Panadapter()                 # the SDRplay's live view (and the wide panadapter)
PANS = {}                          # one more live view for each RTL-SDR dongle in use ("rtl1".."rtl4"), so every radio can play sound at once
REC.owner = PAN                    # the recorder saves what ONE live view plays (chosen when recording starts)


def pan_for(radio):
    """The live-view engine that runs this radio (the SDRplay's when no radio is named)."""
    r = str(radio or "sdrplay")
    if r not in C.RTL_IDS:
        return PAN
    if r not in PANS:
        PANS[r] = Panadapter()
    return PANS[r]


def pan_all():
    return [PAN] + list(PANS.values())


def pan_stop_all():
    for p in pan_all():
        p.stop()
    kill_helpers()                                      # 3.0.0b: whatever is left of a helper goes too, before the logger needs the radios


def pan_running():
    return any(p.running for p in pan_all())
