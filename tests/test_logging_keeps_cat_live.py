"""3.0.0f: Start logging does not restart the Hermes / ANAN / CAT radios either. The control panel keeps them open, the logger reads
each channel's newest reading from it, and the slot pictures keep coming. Tested with the pretend FlexRadio (CAT, control mode)."""
import os, sys, json, time, subprocess, tempfile, urllib.request, socket, threading, glob, csv
HERE = os.path.dirname(os.path.abspath(__file__)); APP = os.path.join(HERE, "..", "app")
sys.path.insert(0, APP); sys.path.insert(0, os.path.join(APP, "radios"))
from radios import cat_sim
class Counting(cat_sim.FakeFlex):
    gui_count = 0
    def _cmd(self, line):
        if line.split("|", 1)[-1] == "client gui": self.gui_count += 1
        return cat_sim.FakeFlex._cmd(self, line)
fx = Counting(slices=0, no_pan_slice=True, gui_pan=True); fx.start()
def mk(s):
    cs = 0
    for ch in s: cs ^= ord(ch)
    return "$%s*%02X\r\n" % (s, cs)
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5); gport = srv.getsockname()[1]
def serve():
    while True:
        try: c, _ = srv.accept()
        except OSError: return
        try:
            for i in range(400):
                c.sendall(mk("GPRMC,123519,A,3519.000,N,08312.000,W,5.0,84.4,230394,003.1,W").encode())
                c.sendall(mk("GPGGA,123519,3519.000,N,08312.000,W,1,08,0.9,545.4,M,46.9,M,,").encode()); time.sleep(0.25)
        except OSError: pass
threading.Thread(target=serve, daemon=True).start()
data = tempfile.mkdtemp(prefix="nt_test_")
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
env = dict(os.environ, NT_DATA=data, PYTHONPATH=APP)
cfg = {"token": "tok", "use_sdrplay": False, "use_cat": True, "use_anan": False, "practice": False, "gps_mode": "iphone", "gps_host": "127.0.0.1",
       "gps_port": gport, "sample_mode": "time", "interval_s": 1,
       "cat_radios": [{"model": "flex6700", "port": "127.0.0.1:%d" % fx.port, "mode": "control"}],
       "channels": [{"mhz": 7.147, "bw_khz": 5, "cal_db": 0, "radio": "cat1", "mode": "LSB"}]}
os.makedirs(os.path.join(data, "Settings"), exist_ok=True)
for p in (os.path.join(data, "config.json"), os.path.join(data, "Settings", "config.json")):
    json.dump(cfg, open(p, "w"))
proc = subprocess.Popen([sys.executable, os.path.join(APP, "nt_app.py"), "--no-browser", "--port", str(port)], env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
def call(path, body=None):
    req = urllib.request.Request("http://127.0.0.1:%d%s?t=tok" % (port, path), data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "X-NT": "1", "Cookie": "nt=tok"})
    return json.loads(urllib.request.urlopen(req, timeout=40).read() or b"{}")
try:
    for _ in range(60):
        try: call("/api/state"); break
        except Exception: time.sleep(0.25)
    call("/api/config", cfg)
    call("/api/slices/start", {})
    for _ in range(80):
        j = call("/api/slices")
        if j.get("frames"): break
        time.sleep(0.25)
    assert j.get("running"), j
    g0 = fx.gui_count; assert g0 >= 1, g0
    call("/api/start", cfg)
    time.sleep(7)
    j = call("/api/slices"); assert j.get("running") and not j.get("error"), j
    assert fx.gui_count == g0, "the pretend Flex must not be reconnected by Start logging (%d -> %d)" % (g0, fx.gui_count)
    rows = []
    for fn in glob.glob(data + "/**/*.csv", recursive=True): rows += list(csv.reader(open(fn, errors="replace")))
    vals = [r for r in rows if len(r) > 7 and r[0] != "time_utc"]
    assert len(vals) >= 3 and any(r[6] not in ("", "nan") for r in vals), rows[:4]
    call("/api/stop", {}); time.sleep(2)
    assert call("/api/slices").get("running"), "the preview must still be running after logging stops"
    print("PASS Start logging leaves the CAT radio open in the live view (no reconnect); the logger read it from there (%d rows)" % len(vals))
finally:
    proc.terminate(); fx.stop() if hasattr(fx, "stop") else None
