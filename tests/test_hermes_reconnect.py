"""3.0.0u: the Hermes comes back by itself after a power loss, and a Hermes that was off at start is found when it comes on."""
import os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.join(ROOT, "app"))
import hl2, nt_logger as RL
chan = {"mhz": 7.1, "bw_khz": 3.0, "radio": "hl2", "slot": 1}
S = {"channels": [chan], "hl2_gain_db": 15}

# A: running, the radio loses power, then comes back at the same address
sim = hl2.Hl2Sim(port=0); P = sim.port
r = RL.HermesLite2(S, "127.0.0.1", 48000, P)
lv = r.measure_all([chan], S)[0][0]; assert lv == lv, "no reading to begin with"
sim.close(); time.sleep(1.0)
sim2 = None
t0 = time.time(); ok = False
for i in range(60):
    if time.time() - t0 > 6 and sim2 is None:
        sim2 = hl2.Hl2Sim(port=P)                                  # power back on
    lv = r.measure_all([chan], S)[0][0]
    if lv == lv and r.reconnects >= 1:
        ok = True; break
    time.sleep(0.2)
assert ok, "the Hermes did not come back by itself (reconnects=%d)" % r.reconnects
r.client.stop(); sim2.close()

# B: off at start (live view keeps trying), then switched on
sim = hl2.Hl2Sim(port=0); P = sim.port; sim.close()
M = RL.MultiRadio({"channels": [chan], "hl2_gain_db": 15}, "127.0.0.1", 48000, P, tolerant=True)
assert "hl2" in M.failed and not M.radios, (M.failed, M.radios)
assert M.retry_failed({"channels": [chan], "hl2_gain_db": 15}) is False
sim3 = hl2.Hl2Sim(port=P)
assert M.retry_failed({"channels": [chan], "hl2_gain_db": 15}) is True and "hl2" in M.radios and not M.failed
lv = M.measure_all([chan], {"hl2_gain_db": 15})[0][0]; assert lv == lv, "no reading after the retry"
M.close(); sim3.close()
# C: a non-tolerant start (logging) still stops with a clear message
try:
    RL.MultiRadio({"channels": [chan]}, "127.0.0.1", 48000, P, tolerant=False); raise SystemExit("should have failed")
except (RuntimeError, SystemExit) as e:
    assert "Hermes" in str(e) or "radio" in str(e).lower(), e
print("PASS the Hermes reconnects after a power loss and is picked up when switched on late")
