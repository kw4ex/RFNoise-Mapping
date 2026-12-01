"""A pretend SoapySDR with one RTL-SDR dongle, for tests. It streams noise plus a few steady carriers."""
import os
import time
import numpy as np
SOAPY_SDR_RX = 1
SOAPY_SDR_CF32 = "CF32"
SOAPY_SDR_ERROR = 3
def SoapySDR_setLogLevel(x): pass

import os
def _log(m):
    f = os.environ.get("FAKE_SOAPY_LOG")
    if f:
        with open(f, "a") as h: h.write(m + "\n")

class _R:
    def __init__(self, ret): self.ret = ret

class Device:
    _open = set()
    @staticmethod
    def enumerate(args=""):
        if "rtlsdr" in str(args):
            n = int(os.environ.get("FAKE_SOAPY_N", "1"))
            # like the real driver: a dongle that is already open (held by this program) is not listed any more
            return [{"driver": "rtlsdr", "serial": "0000000%d" % (k + 1), "label": "Generic RTL2832U :: 0000000%d" % (k + 1)} for k in range(n)
                    if "0000000%d" % (k + 1) not in Device._open]
        return []
    def __init__(self, args=None):
        s = (dict(args).get("serial") if args else None) or "00000001"
        if s in Device._open: raise RuntimeError("SoapySDR::Device::make() no match / device busy")
        Device._open.add(s)
        self.rate = 2_048_000.0; self.freq = 100e6; self.t = 0.0; self.rng = np.random.default_rng(3)
    def setSampleRate(self, d, c, r):
        r = float(r)
        if r <= 225000 or r > 3200000 or (300000 < r <= 900000): raise RuntimeError("setSampleRate failed: RTL-SDR does not support this sample rate")
        self.rate = r
    def setBandwidth(self, d, c, b): pass
    def setGainMode(self, d, c, m): _log("setGainMode %s" % bool(m))
    def setGain(self, d, c, *a):
        self.gain = float(a[-1]); _log("setGain %g" % self.gain)
    def setFrequency(self, d, c, f):
        self.freq = float(f); _log("setFrequency %.0f" % f)
    def writeSetting(self, k, v): _log("writeSetting %s=%s" % (k, v))
    def setDCOffsetMode(self, *a): pass
    def setupStream(self, d, f): return object()
    def activateStream(self, s): pass
    def deactivateStream(self, s): pass
    def closeStream(self, s): pass
    def readStream(self, s, bufs, n, timeoutUs=0):
        if timeoutUs == 0: return _R(-1)           # nothing queued
        b = bufs[0]; n = min(n, len(b)); fs = self.rate
        time.sleep(n / fs * 0.2)
        t = self.t + np.arange(n) / fs; self.t += n / fs
        x = (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) * 0.003
        for f, a in ((100.0e6, 0.05), (100.3e6, 0.02), (99.7e6, 0.01), (7.1e6, 0.03)):
            off = f - self.freq
            if abs(off) < fs * 0.48: x = x + a * np.exp(2j * np.pi * off * t)
        dc = float(os.environ.get("FAKE_SOAPY_DC", "0"))          # the dongle's own spike at the centre of its picture
        if dc: x = x + dc * (1 + 0.5j)
        x = x * (10 ** ((getattr(self, 'gain', 20.0) - 20.0) / 20.0))        # the signals grow with the gain, like a real dongle
        x = np.clip(x.real, -1, 1) + 1j * np.clip(x.imag, -1, 1)
        b[:n] = x.astype(np.complex64)
        return _R(n)
