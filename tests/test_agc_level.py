"""The sound's AGC (2.0.0m): a steady speech-like signal keeps a steady volume whether it is weak or loud, a sudden loud
signal is turned down at once (no long burst of distortion), and the volume comes back up slowly (not at once)."""
import os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import hl2_audio as H

errs = []
FS = H.AUDIO_RATE


def speech(level, secs=20, seed=1):
    rng = np.random.default_rng(seed); n = int(FS * secs); t = np.arange(n) / FS
    ph = 2 * np.pi * np.cumsum(120 + 20 * np.sin(2 * np.pi * 0.7 * t)) / FS
    a = sum(np.sin(k * ph) / k for k in range(1, 12)); env = np.zeros(n); pos = 0
    while pos < n:
        L = int(rng.uniform(0.12, 0.30) * FS); amp = rng.uniform(0.5, 1.0); gap = int(rng.uniform(0.03, 0.25) * FS)
        e = np.hanning(L) ** 0.7 * amp; k = max(0, min(L, n - pos)); env[pos:pos + k] = e[:k]; pos += L + gap
    s = a * env
    return (s / np.max(np.abs(s)) * level).astype(np.float32)


def run(x, speed="medium", block=1080):
    lev = H.Leveller(FS, 1e-4); out = []
    for i in range(0, len(x) - block + 1, block):
        out.append(np.tanh(lev.apply(x[i:i + block], speed, 1.0, 0.0, 0.7)) * 0.72)
    return np.concatenate(out)


def wander(o):
    sl = []
    for i in range(0, len(o) - FS, FS):
        seg = o[i:i + FS]; m = np.abs(seg) > 0.05
        if m.sum() > 200: sl.append(20 * np.log10(np.sqrt(np.mean(seg[m] ** 2))))
    return float(np.ptp(sl))


# 1) weak and loud give the same steady volume (before 2.0.0m a loud signal wandered about 7 dB)
w_weak, w_loud = wander(run(speech(0.003))), wander(run(speech(0.03)))
if w_loud > 2.5: errs.append("loud signal volume wanders %.1f dB" % w_loud)
if abs(w_loud - w_weak) > 1.5: errs.append("weak %.1f dB and loud %.1f dB behave differently" % (w_weak, w_loud))
# 2) nothing is driven into the limiter for long
o = run(speech(0.03))
if np.mean(np.abs(o) > 0.7) > 0.01: errs.append("too much limiting")
# 3) a sudden 30 dB louder signal: the first 50 ms may be loud, the next 100 ms must already be down at a normal level
lev = H.Leveller(FS, 1e-4)
quiet = (np.sin(2 * np.pi * 800 * np.arange(FS) / FS) * 0.001).astype(np.float32)
loud = (np.sin(2 * np.pi * 800 * np.arange(FS) / FS) * 0.03).astype(np.float32)
lev.apply(quiet, "medium", 1.0, 0.0, 0.7)
y = np.tanh(lev.apply(loud[:2400], "medium", 1.0, 0.0, 0.7)) * 0.72
late = float(np.max(np.abs(y[1200:])))
if not (0.2 < late < 0.75): errs.append("after a loud step the level is %.2f" % late)
# 4) release is slow: 0.05 s after a loud burst ends, a quiet tone is still turned down (gain has not jumped back up)
lev = H.Leveller(FS, 1e-4)
lev.apply(loud[:6000], "medium", 1.0, 0.0, 0.7)
y2 = np.tanh(lev.apply(quiet[:600], "medium", 1.0, 0.0, 0.7)) * 0.72
q = float(np.max(np.abs(y2[60:])))      # (the first 2 ms is the end of the loud burst, delayed)
if q > 0.12: errs.append("volume came back up too fast: %.2f" % q)
print("PASS AGC keeps a steady, level-independent volume; errors: %s" % errs if not errs else "FAIL %s" % errs)
sys.exit(1 if errs else 0)
