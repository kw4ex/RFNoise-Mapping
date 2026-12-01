"""
hl2_audio.py - sound from the Hermes Lite 2 while it is measuring.

The Hermes Lite 2 streams every receiver all the time, whether anyone listens or not. So while a
drive is being logged, the samples for each of its frequency slots are already arriving; this file
turns them into audio (AM, SAM, USB, LSB, narrow FM) and can record each slot to its own small
WAV file. None of this touches the measurements - it only reads the same stream.

One SliceSound object manages the audio of all slots in one program. Listening streams the sound
to the control panel; recording writes a mono 12,000 samples/second WAV into the Recordings folder.
Several slots can record at the same time; the panel listens to one slot at a time.
"""

import collections
import math
import os
import threading
import time

import numpy as np

AUDIO_RATE = 12000                    # audio samples per second (all Hermes rates divide evenly into it)
MODES = ("AM", "SAM", "USB", "LSB", "NFM")
BW_DEF = {"AM": 8000.0, "SAM": 8000.0, "USB": 2800.0, "LSB": 2800.0, "NFM": 12000.0}
# volume levelling ("AGC"): how fast the volume recovers after a loud peak. Off = a fixed gain, so the
# background noise keeps its true level next to the signals (best for hunting noise).
AGC_DECAY = {"slow": 0.995, "medium": 0.95, "fast": 0.80, "off": None}      # (the keys are the choices; the timing is in AGC_TIME)
# AGC timing in real seconds: (hang = how long the volume stays turned down after a loud peak, release = how long it then
# takes to come back up by 20 dB). A loud burst turns the volume down at once, holds briefly, then recovers smoothly.
AGC_TIME = {"slow": (0.15, 0.5, 2.0), "medium": (0.02, 0.09, 1.41), "fast": (0.02, 0.08, 2.0)}    # (hang s, release s per 20 dB, biggest drop per step: 1.41x = 3 dB)
AGC_DEF = "medium"
FIXED_GAIN = 2000.0                   # AGC off: audio = tanh(sample * this), so loud signals are limited, not clipped
REC_MAX_S = 3600                      # a recording stops itself after an hour (about 83 MB would be 1 h; see below)


def _lp_taps(n, cut_hz, rate):
    k = np.arange(n) - (n - 1) / 2.0
    h = np.sinc(2.0 * cut_hz / rate * k) * np.kaiser(n, 7.0)
    return (h / np.sum(h)).astype(np.complex64)


class Leveller:
    """The sound's automatic volume (AGC), like the one in a radio: it turns the volume DOWN at once when a loud signal arrives
    (the sound is delayed 2 ms so the gain is ready before the peak), HOLDS it for a moment, then lets it come back UP slowly.
    (Before 2.0.0m the volume came back up almost at once and went down slowly, and only for loud signals, so a loud station's
    volume rose and fell by several dB over a second or two.)"""
    ATT_S = 0.002                                   # attack: how fast the volume goes down for a louder signal
    TIMES = {"fast": (0.0, 0.05), "medium": (0.10, 0.25), "slow": (0.5, 1.0)}      # (hold seconds, release time constant seconds)

    def __init__(self, rate=AUDIO_RATE, floor=1e-4):
        self.rate = float(rate)
        self.floor = float(floor)
        self.env = self.floor                       # the level the AGC is following
        self.ref = 0.0                              # a slow average of it (for the "strength" setting)
        self.hang = 0                               # samples left to hold
        self.look = max(1, int(round(self.ATT_S * self.rate)))      # 2 ms of delay, so the gain is set before the peak arrives
        self.tail = np.zeros(self.look, np.float32)

    def apply(self, a, speed="medium", recovery=1.0, strength_db=0.0, target=0.7):
        """a: float samples. Returns a * target / level, delayed by 2 ms (same length as a)."""
        x = np.asarray(a, np.float32)
        n = x.size
        if n == 0:
            return x
        hold_s, tau = self.TIMES.get(speed, self.TIMES["medium"])
        tau = tau / max(0.1, float(recovery))
        fs = self.rate
        att = 1.0 - math.exp(-1.0 / (self.ATT_S * fs))
        dec = math.exp(-1.0 / (tau * fs))
        hold = int(hold_s * fs)
        cap = 10.0 ** (strength_db / 20.0) if strength_db > 0.0 else 0.0     # strength setting: the most one burst may turn the volume down
        kref = 1.0 / fs
        env, hang, ref, fl = self.env, self.hang, self.ref, self.floor
        g = [0.0] * n
        i = 0
        for v in np.abs(x).tolist():
            if cap and ref > 2e-3:
                lim = ref * cap
                if v > lim:
                    v = lim
            if v > env:
                env += att * (v - env)
                hang = hold
            elif v > 0.7 * env:
                hang = hold                          # still near the peak: keep holding
            elif hang > 0:
                hang -= 1
            else:
                env *= dec                           # then come back up slowly
            if env < fl:
                env = fl
            ref += (env - ref) * kref
            g[i] = target / env
            i += 1
        self.env, self.hang, self.ref = env, hang, ref
        xd = np.concatenate((self.tail, x))
        self.tail = xd[n:].copy()
        return xd[:n] * np.asarray(g, np.float32)


_LAST_NOTE = {}


def _note(key, text, every=60.0):
    """Write one line to the program log, at most once per `every` seconds per kind (so the log stays readable)."""
    now = time.time()
    if now - _LAST_NOTE.get(key, 0.0) < every:
        return
    _LAST_NOTE[key] = now
    try:
        import nt_log as _L
        _L.info(text)
    except Exception:
        pass


class WavRecorder:
    """A plain mono 16-bit WAV file at AUDIO_RATE. The header is kept valid as it grows,
    so even a file from a crash or power loss plays."""

    def __init__(self, path):
        self.path = path
        self.n = 0
        self.f = open(path, "wb")
        self._header()

    def _header(self):
        n = self.n * 2
        hd = b"RIFF" + (36 + n).to_bytes(4, "little") + b"WAVE"
        hd += b"fmt " + (16).to_bytes(4, "little") + (1).to_bytes(2, "little") + (1).to_bytes(2, "little")
        hd += AUDIO_RATE.to_bytes(4, "little") + (AUDIO_RATE * 2).to_bytes(4, "little")
        hd += (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
        hd += b"data" + n.to_bytes(4, "little")
        self.f.seek(0)
        self.f.write(hd)
        self.f.seek(44 + n)

    def feed(self, a):                 # a = int16 numpy array
        if self.f is None:
            return
        self.f.write(a.tobytes())
        old = self.n
        self.n += len(a)
        if self.n // AUDIO_RATE != old // AUDIO_RATE:      # refresh the header about once a second
            self._header()
            self.f.flush()

    def seconds(self):
        return self.n / float(AUDIO_RATE)

    def close(self):
        if self.f is None:
            return
        self._header()
        self.f.close()
        self.f = None


class _SliceDemod:
    """Turns one receiver's sample stream into audio. Runs in its own small thread."""

    def __init__(self, client, rx, rate, mode, bw, agc=None):
        self.client, self.rx, self.rate = client, rx, int(rate)
        self.decim = max(1, self.rate // AUDIO_RATE)
        self.agc = AGC_DEF
        self.set_mode(mode, bw, agc)
        self.count = client.count[rx]              # start from "now", not from old samples
        self.tail = np.zeros(0, np.complex64)
        self.phase = 0
        self.car = 0.0 + 0.0j                      # SAM carrier tracker
        self.lev = Leveller(AUDIO_RATE, 1e-4)      # the AGC (2.0.0m)
        self.dc = 0.0
        self.prev = 0.0 + 0.0j                     # NFM phase memory
        self.audio = collections.deque(maxlen=30)  # (seq, bytes)
        self.aseq = 0
        self.rec = None
        self.lock = threading.Lock()
        self.listen = False
        self.stop_flag = threading.Event()
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()

    def set_mode(self, mode, bw=None, agc=None):
        if agc in AGC_DECAY:
            self.agc = agc
        mode = mode if mode in MODES else "AM"
        bw = float(bw or BW_DEF[mode])
        bw = min(max(bw, 200.0), min(16000.0, self.rate * 0.8))
        self.mode, self.bw = mode, bw
        cut = min(bw / 2.0 if mode in ("AM", "SAM", "NFM") else bw, AUDIO_RATE * 0.48, self.rate * 0.45)
        self.taps = _lp_taps(161, max(cut, 300.0), self.rate)
        if mode in ("USB", "LSB"):
            # a one-sided filter at the final rate: lowpass moved up (USB) or down (LSB)
            n = np.arange(129)
            centre = (150.0 + bw) / 2.0 * (1 if mode == "USB" else -1)
            half = max((bw - 150.0) / 2.0, 150.0)
            self.taps2 = (_lp_taps(129, half, AUDIO_RATE) * np.exp(2j * np.pi * centre / AUDIO_RATE * n)).astype(np.complex64)
        else:
            self.taps2 = None
        self.tail2 = np.zeros(0, np.complex64)

    def _pull(self):
        c = self.client.count[self.rx]
        n = c - self.count
        if n <= 0:
            return None
        ring = self.client.ring[self.rx]
        if n > ring.size - 8192:                   # fell behind (busy computer): skip ahead
            self.count = c - ring.size // 2
            n = c - self.count
            _note("behind", "sound: the computer fell behind reading receiver %d, so some radio samples were skipped (you hear a gap)" % self.rx)
        idx = np.arange(self.count, c) % ring.size
        x = ring[idx].copy()
        self.count = c
        return x

    def _loop(self):
        while not self.stop_flag.is_set():
            time.sleep(0.09)
            try:
                x = self._pull()
                if x is None or x.size < self.decim * 4:
                    continue
                a = self._process(x)
                if a is None or not len(a):
                    continue
                with self.lock:
                    if self.listen:
                        self.aseq += 1
                        self.audio.append((self.aseq, a.tobytes()))
                    if self.rec is not None:
                        self.rec.feed(a)
                        if self.rec.seconds() >= REC_MAX_S:
                            self.rec.close()
                            self.rec = None
            except Exception:
                time.sleep(0.3)

    def _process(self, x):
        # 1. lowpass with memory across blocks, then take every Dth sample
        ntaps = len(self.taps)
        xc = np.concatenate((self.tail, x))
        if xc.size < ntaps:
            self.tail = xc
            return None
        y = np.convolve(xc, self.taps, "valid")
        self.tail = xc[-(ntaps - 1):]
        start = (-self.phase) % self.decim
        y = y[start::self.decim]
        self.phase = (self.phase + (xc.size - ntaps + 1)) % self.decim
        if not y.size:
            return None
        # 2. demodulate at AUDIO_RATE
        m = self.mode
        if m in ("USB", "LSB"):
            n2 = len(self.taps2)
            yc = np.concatenate((self.tail2, y))
            if yc.size < n2:
                self.tail2 = yc
                return None
            z = np.convolve(yc, self.taps2, "valid")
            self.tail2 = yc[-(n2 - 1):]
            a = z.real.astype(np.float32)
        elif m == "NFM":
            yy = np.concatenate(([self.prev], y))
            self.prev = y[-1]
            a = np.angle(yy[1:] * np.conj(yy[:-1])).astype(np.float32) * (1.0 / math.pi)
        elif m == "SAM":
            # follow the carrier with a slow filter, then use it to straighten the signal
            k = math.exp(-2.0 * math.pi * 40.0 / AUDIO_RATE)
            car = np.empty(len(y), np.complex64)
            c = self.car
            for i, v in enumerate(y):
                c = k * c + (1.0 - k) * v
                car[i] = c
            self.car = c
            mag = np.abs(car) + 1e-9
            a = (y * np.conj(car) / mag).real.astype(np.float32)
        else:                                       # AM
            a = np.abs(y).astype(np.float32)
        # 3. remove the slow average (hum/dc), level the volume, make int16
        k = 0.995
        dc = self.dc
        out = np.empty(len(a), np.float32)
        for i, v in enumerate(a):
            dc = k * dc + (1 - k) * v
            out[i] = v - dc
        self.dc = dc
        decay = AGC_DECAY.get(self.agc)
        import nt_common as _C
        tune = _C.audio_tune()
        if decay is None:                           # AGC off: fixed gain, true background level (the volume is a setting)
            gain = 10.0 ** (tune["agc_off_db"] / 20.0) if tune["agc_off_db"] != 66.0 else FIXED_GAIN
            return (np.tanh(out * gain) * 0.8 * 32767.0).astype(np.int16)
        y = self.lev.apply(out, self.agc, tune["agc_recovery"], tune["agc_strength_db"], 0.7)
        return (np.tanh(y) * 0.72 * 32767.0).astype(np.int16)      # soft limiter: a burst is rounded off, not clipped

    def get_audio(self, after):
        with self.lock:
            chunks = [b for s, b in self.audio if s > after]
            last = self.aseq
            if len(chunks) > 15 and after > 0:
                _note("late", "sound: the browser fetched the sound too late (%d pieces waiting, only 15 kept), so about %d pieces were lost (you hear a gap). "
                              "A busy or hidden browser tab can do this." % (len(chunks), len(chunks) - 15))
        return b"".join(chunks[-15:]), last

    def close(self):
        self.stop_flag.set()
        self.th.join(timeout=1.0)
        with self.lock:
            if self.rec is not None:
                self.rec.close()
                self.rec = None


class _FlexSound:
    """The sound of one Flex slice. The radio does the tuning, filtering, AGC and demodulation; the slice has its own DAX audio
    stream (24 kHz), which is brought to the panel's 12 kHz here. Same face as _SliceDemod (listen / rec / get_audio / close)."""

    def __init__(self, api, mode, bw, agc=None):
        self.api = api
        self.mode, self.bw, self.agc = mode, float(bw or BW_DEF.get(mode, 3000.0)), (agc or AGC_DEF)
        self.audio = collections.deque(maxlen=30)
        self.aseq = 0
        self.rec = None
        self.lock = threading.Lock()
        self.listen = False
        self.tail = np.zeros(0, np.float32)
        self.taps = np.real(_lp_taps(65, 5400.0, 24000)).astype(np.float32)
        self.stop_flag = threading.Event()
        self.err = ""
        self.t_start = time.time()
        self.told = False
        api.audio_start()                          # raises (and the panel says why) if the radio refuses
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()

    def set_mode(self, mode, bw=None, agc=None):   # the slot's mode and filter already go to the radio with the slot (0.5.0)
        self.mode = mode if mode in MODES else self.mode
        if bw:
            self.bw = float(bw)
        if agc in AGC_DECAY:
            self.agc = agc

    def _loop(self):
        while not self.stop_flag.is_set():
            time.sleep(0.09)
            try:
                x = self.api.audio_pull()
                if x.size:
                    self.last_x = time.time()
                if not x.size:
                    if not self.told and time.time() - self.t_start > 4.0 and time.time() - getattr(self, 'last_x', self.t_start) > 4.0:       # nothing came: say what did arrive, for the log
                        self.told = True
                        try:
                            import nt_log
                            L = self.api.link
                            nt_log.warn("Flex: no sound has arrived from the radio's audio stream after 4 s. Audio packets seen: %d (classes %s); "
                                        "UDP spectrum packets: %d; problem: %s; our stream: 0x%X; sound packets per stream: %s" % (L.audio_pkts, dict(L.audio_cls) or "none", L.fft_packets, L.fft_error or "none", getattr(self.api, "audio_sid", 0) or 0, dict(L.audio_sids)))
                        except Exception:
                            pass
                    continue
                if not getattr(self, "lvl_told", False) and time.time() - self.t_start > 6.0:
                    self.lvl_told = True
                    try:
                        import nt_log
                        nt_log.info("Flex: sound from the radio is arriving, level %.1f dB below full scale (peak %.4f)." % (20 * np.log10(max(float(np.sqrt(np.mean(x * x))), 1e-9)), float(np.max(np.abs(x)))))
                    except Exception:
                        pass
                xc = np.concatenate((self.tail, x))
                n = len(self.taps)
                if xc.size < n + 2:
                    self.tail = xc
                    continue
                y = np.convolve(xc, self.taps, "valid")
                self.tail = xc[-(n - 1):]
                a = np.clip(y[::2] * 32767.0 * 0.9, -32767, 32767).astype(np.int16)
                with self.lock:
                    if self.listen:
                        self.aseq += 1
                        self.audio.append((self.aseq, a.tobytes()))
                    if self.rec is not None:
                        self.rec.feed(a)
                        if self.rec.seconds() >= REC_MAX_S:
                            self.rec.close()
                            self.rec = None
            except Exception as e:
                self.err = str(e)
                time.sleep(0.3)

    def get_audio(self, after):
        with self.lock:
            chunks = [b for s, b in self.audio if s > after]
            last = self.aseq
            if len(chunks) > 15 and after > 0:
                _note("late", "sound: the browser fetched the sound too late (%d pieces waiting, only 15 kept), so about %d pieces were lost (you hear a gap). "
                              "A busy or hidden browser tab can do this." % (len(chunks), len(chunks) - 15))
        return b"".join(chunks[-15:]), last

    def close(self):
        self.stop_flag.set()
        self.th.join(timeout=1.0)
        with self.lock:
            if self.rec is not None:
                self.rec.close()
                self.rec = None


class SliceSound:
    """All the slice audio of one program. lookup(ch) must return (client, rx, rate) for a
    Hermes Lite 2 slot, or None for a slot on another radio."""

    def __init__(self):
        self.lookup = None
        self.rec_dir = ""
        self.slices = {}
        self.lock = threading.Lock()

    def attach(self, lookup, rec_dir):
        self.stop_all()
        self.lookup = lookup
        self.rec_dir = rec_dir

    def _get(self, ch, mode=None, bw=None, agc=None):
        with self.lock:
            d = self.slices.get(ch)
            if d is None:
                if self.lookup is None:
                    raise ValueError("The radio is not running.")
                got = self.lookup(ch)
                if not got:
                    raise ValueError("Sound works on the Hermes Lite 2, ANAN and Flex (Control mode) slots here. This slot is measured by "
                                     "another radio that cannot stream sound while it is measuring.")
                if got[0] == "flex":
                    d = _FlexSound(got[1], mode or "AM", bw, agc)
                else:
                    client, rx, rate = got
                    d = _SliceDemod(client, rx, rate, mode or "AM", bw, agc)
                self.slices[ch] = d
        if mode:
            d.set_mode(mode, bw, agc)
        return d

    def radio_mute(self, ch, on):
        """Mute the Flex slice at the radio itself (not just here). Only a Flex in Control mode can do this."""
        if self.lookup is None:
            raise ValueError("The radio is not running.")
        got = self.lookup(ch)
        if not got or got[0] != "flex":
            raise ValueError("Muting at the radio works for a Flex slot (Control mode).")
        return got[1].set_radio_mute(on)

    def listen(self, ch, on, mode=None, bw=None, agc=None):
        if not on:
            with self.lock:
                d = self.slices.get(ch)
                if d:
                    d.listen = False
                    self._reap(ch)
            return
        self._get(ch, mode, bw, agc).listen = True

    def set_mode(self, ch, mode, bw=None, agc=None):
        with self.lock:
            d = self.slices.get(ch)
        if d:
            d.set_mode(mode, bw, agc)

    def record(self, ch, on, label="slice", mode=None, bw=None, agc=None):
        if not on:
            with self.lock:
                d = self.slices.get(ch)
                out = ""
                if d and d.rec is not None:
                    out = os.path.basename(d.rec.path)
                    d.rec.close()
                    d.rec = None
                self._reap(ch)
                return out
        d = self._get(ch, mode, bw, agc)
        with d.lock:
            if d.rec is None:
                os.makedirs(self.rec_dir, exist_ok=True)
                name = "%s_%s.wav" % (label, time.strftime("%Y%m%d_%H%M%S"))
                d.rec = WavRecorder(os.path.join(self.rec_dir, name))
        return os.path.basename(d.rec.path)

    def _reap(self, ch):               # inside self.lock: drop a slice nobody uses any more
        d = self.slices.get(ch)
        if d and not d.listen and d.rec is None:
            self.slices.pop(ch, None)
            threading.Thread(target=d.close, daemon=True).start()

    def audio(self, ch, after):
        with self.lock:
            d = self.slices.get(ch)
        if d is None:
            return b"", int(after)
        data, last = d.get_audio(int(after))
        return data, last

    def status(self):
        out = {}
        with self.lock:
            for ch, d in self.slices.items():
                st = {"listen": d.listen, "mode": d.mode, "bw": d.bw, "agc": d.agc}
                if d.rec is not None:
                    st["rec_file"] = os.path.basename(d.rec.path)
                    st["rec_s"] = round(d.rec.seconds(), 1)
                out[str(ch)] = st
        return out

    def stop_all(self):
        with self.lock:
            ds = list(self.slices.values())
            self.slices = {}
        for d in ds:
            d.close()


SND = SliceSound()
