"""3.0.0a: every radio runs in a helper process of its own. A driver crash (simulated here by killing the helper hard, as a Windows
'access violation' would) only stops that one slot: the other radio keeps streaming, and the stopped slot can be started again."""
import os, sys, time, signal
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
sys.path[:0]=[APP, ROOT+"/tests/fake_soapy"]
os.environ["NT_DATA"]=__import__("tempfile").mkdtemp(); os.environ["FAKE_SOAPY_N"]="2"
import panadapter as P

def prm(r): return {"radio": r, "center": 100.1e6, "rate": 2_000_000, "gain_db": 20}
def seq(p):
    f = p.get_frame(-1); return f.get("seq", 0)

if __name__ == "__main__":
    a, b = P.pan_for("rtl1"), P.pan_for("rtl2")
    a.start(prm("rtl1"), False); b.start(prm("rtl2"), False)
    time.sleep(2.5)
    assert a.running and b.running and seq(a) > 5 and seq(b) > 5, (seq(a), seq(b), a.error, b.error)
    pa, pb = a.src.proc.pid, b.src.proc.pid
    assert pa != pb and pa != os.getpid()
    os.kill(pa, signal.SIGKILL)                      # the driver crash: that helper dies instantly, without any chance to clean up
    s0 = seq(b); time.sleep(2.0)
    assert not a.running and "helper program stopped" in a.error, (a.running, a.error)
    assert b.running and seq(b) > s0 + 5, "the other radio must keep streaming (%s -> %s)" % (s0, seq(b))
    a.start(prm("rtl1"), False); time.sleep(2.0)    # the stopped slot starts again with a new helper
    assert a.running and seq(a) > 3 and a.src.proc.pid not in (pa, pb), (a.running, a.error)
    # a helper that outlives its view (a stuck stop) must be ended before the logger starts: pan_stop_all kills every helper
    leftover = P.ProcSource("rtl", prm("rtl1"))
    assert leftover.proc.is_alive()
    P.pan_stop_all()
    assert not leftover.proc.is_alive() and not P._HELPERS, "no helper may survive pan_stop_all"
    assert not a.running and not b.running
    print("PASS a crashed radio helper stops only its own slot; the other slot kept streaming and the crashed one restarted")
