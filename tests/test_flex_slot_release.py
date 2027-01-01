"""3.0.0y: a Flex that can run only 2 slices. Slots 1 and 2 are open; slot 2 is switched off; slot 3 then gets the freed slice
(before, slot 3 kept saying 'no room for another slice' until the program was restarted)."""
import os, sys, time
_app = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
sys.path.insert(0, _app); sys.path.insert(0, os.path.join(_app, "radios"))
from radios import cat_sim, cat_engine as E

fx = cat_sim.FakeFlex(slices=0, no_pan_slice=True, gui_pan=True, max_slices=2); fx.start()
r = E.CatRadio({"model": "flex6300", "port": "127.0.0.1:%d" % fx.port, "mode": "control"})
freqs = {1: 7.195e6, 2: 7.109e6, 3: 3.950e6}

def rnd(slots):
    out = {}
    for s in slots:
        r.cur = s
        lv = r.measure(freqs[s], 5e3, 0, 0, {})
        out[s] = (lv, r.last_error)
    r.release_idle(set(slots))
    return out

for _ in range(20):
    res = rnd([1, 2])
    if all(res[k][0] == res[k][0] for k in res): break
    time.sleep(0.1)
assert all(res[k][0] == res[k][0] for k in res), res
res = rnd([1, 2, 3])
assert res[3][0] != res[3][0] and "no room" in res[3][1], res[3]          # a third slice is refused
# slot 2 is switched off: after a few seconds its slice goes back and slot 3 gets it
ok = False
for _ in range(80):
    res = rnd([1, 3])
    if res[3][0] == res[3][0]:
        ok = True; break
    time.sleep(0.1)
assert ok, "slot 3 never got a slice: %s" % (res,)
assert res[1][0] == res[1][0], "slot 1 lost its reading"
assert any("slice remove" in l for l in fx.log)
print("PASS a slot switched off hands its slice back, and the next slot gets it on a 2-slice Flex")
r.close(); fx.stop()
