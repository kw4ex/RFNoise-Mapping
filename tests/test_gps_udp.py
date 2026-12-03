"""3.0.0r: a GPS app that sends its NMEA by UDP to this computer (NMEA Send Location) works: the program listens on a port."""
import os, sys, json, time, socket, subprocess, tempfile, types
APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"); sys.path.insert(0, APP)
import nt_logger as RL

def sent(body):
    c = 0
    for ch in body: c ^= ord(ch)
    return "$%s*%02X\r\n" % (body, c)

def freeport():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

# 1. the listener: several sentences in one datagram, and one per datagram
port = freeport()
g = RL.NmeaGps("udp:%d" % port); g.start(); time.sleep(0.6)
assert "listening" in g.status and str(port) in g.status, g.status
tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for i in range(6):
    tx.sendto((sent("GPGGA,160214.928,3413.984,N,08400.686,W,1,09,0.9,300.0,M,-30.0,M,,") + sent("GPRMC,160214.928,A,3413.984,N,08400.686,W,5.0,90.0,021226,,,A")).encode(), ("127.0.0.1", port))
    time.sleep(0.2)
f = g.latest()
assert f is not None and abs(f.lat - 34.2331) < 0.001 and abs(f.lon + 84.0114) < 0.001 and abs(f.course_deg - 90) < 0.1 and f.sats == 9, f
assert g.status == "fix OK" and g.lines >= 12, (g.status, g.lines)
g.stop(); time.sleep(1.3)
# 2. after stop the port is free again (a restart of the monitor must not hit "address in use")
chk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); chk.bind(("", port)); chk.close()

# 3. the program builds the right spec
import nt_app
cfg = {"practice": False, "gps_mode": "iphone", "gps_host": "", "gps_port": 11123, "gps_proto": "udp"}
assert nt_app.App.gps_spec(types.SimpleNamespace(cfg=cfg)) == "udp:11123"            # no phone address needed for UDP
cfg["gps_proto"] = "tcp"
try: nt_app.App.gps_spec(types.SimpleNamespace(cfg=cfg)); raise SystemExit("TCP with no address must still ask for it")
except ValueError: pass
cfg["gps_host"] = "172.20.10.1"
assert nt_app.App.gps_spec(types.SimpleNamespace(cfg=cfg)) == "tcp:172.20.10.1:11123"

# 4. through the real program and page
data = tempfile.mkdtemp(); s = socket.socket(); s.bind(("127.0.0.1", 0)); web = s.getsockname()[1]; s.close()
for d in ("Settings", "Maps", "Drives"): os.makedirs(data + "/" + d, exist_ok=True)
for p in (data + "/config.json", data + "/Settings/config.json"): json.dump({"token": "tok", "practice": True}, open(p, "w"))
env = dict(os.environ, NT_DATA=data, PYTHONPATH=APP)
pr = subprocess.Popen([sys.executable, APP + "/nt_app.py", "--no-browser", "--port", str(web)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = b.new_page(viewport={"width": 1300, "height": 1000}); errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?t=tok" % web); time.sleep(3)
        up = freeport()
        pg.evaluate("hwOpen()"); time.sleep(1)
        pg.evaluate("(()=>{ document.getElementById('practice').checked=false; document.getElementById('gm1').checked=true; document.getElementById('gProto').value='udp'; document.getElementById('gPort').value=%d; showGpsFields(); })()" % up)
        assert pg.evaluate("getComputedStyle(document.getElementById('gHostBox')).display") == "none"
        assert pg.evaluate("getComputedStyle(document.getElementById('fUdpHelp')).display") != "none"
        assert pg.evaluate("getComputedStyle(document.getElementById('fIphoneTest')).display") == "none"          # that button is for the TCP kind
        # the choice must save by itself when it changes (no other button pressed)
        pg.evaluate("document.getElementById('practice').dispatchEvent(new Event('change',{bubbles:true}))"); time.sleep(1.0)      # Practice mode off (saves by itself)
        pg.evaluate("(()=>{ for(const id of ['gProto','gPort']) document.getElementById(id).dispatchEvent(new Event('change',{bubbles:true})); })()"); time.sleep(1.0)
        r = pg.evaluate("api('/api/gps')"); time.sleep(0.5)
        for i in range(8):
            tx.sendto(sent("GPRMC,160214.928,A,3413.984,N,08400.686,W,2.0,45.0,021226,,,A").encode(), ("127.0.0.1", up)); time.sleep(0.3)
            r = pg.evaluate("api('/api/gps')")
        assert r["state"] == "fix" and abs(r["lat"] - 34.2331) < 0.001, r
        assert r.get("udp_port") == up and isinstance(r.get("ips"), list), r
        pg.evaluate("gpsShow(%s)" % json.dumps(r)); 
        # back to TCP: the phone address box is back
        pg.evaluate("(()=>{ document.getElementById('gProto').value='tcp'; showGpsFields(); })()")
        assert pg.evaluate("getComputedStyle(document.getElementById('gHostBox')).display") != "none"
        assert not errs, errs
        b.close()
finally:
    pr.kill()
print("PASS UDP GPS: the program listens, several sentences per packet work, the port is freed on stop, the page switches the fields, a fix arrives")
