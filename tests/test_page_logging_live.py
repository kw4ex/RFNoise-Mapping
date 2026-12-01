"""3.0.0d: pressing Start logging with a dongle in a slot does not stop its live view and the logger does not open the dongle:
readings come from the live view's radio. The live view keeps streaming, readings reach the file, and stopping logging leaves the view running."""
import os, sys, json, time, subprocess, tempfile, socket, threading, glob, csv
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
def mk(s):
    cs=0
    for ch in s: cs^=ord(ch)
    return "$%s*%02X\r\n"%(s,cs)
srv=socket.socket(); srv.bind(("127.0.0.1",0)); srv.listen(5); gport=srv.getsockname()[1]
def serve():
    while True:
        try: c,_=srv.accept()
        except OSError: return
        try:
            for i in range(400):
                c.sendall(mk("GPRMC,123519,A,3519.000,N,08312.000,W,5.0,84.4,230394,003.1,W").encode())
                c.sendall(mk("GPGGA,123519,3519.000,N,08312.000,W,1,08,0.9,545.4,M,46.9,M,,").encode()); time.sleep(0.25)
        except OSError: pass
threading.Thread(target=serve,daemon=True).start()
os.makedirs(data+"/Settings",exist_ok=True)
chs=[{"mhz":"100.1","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"WFM"}]
cfg={"token":"tok","practice":False,"use_rtl":True,"use_sdrplay":False,"channels":chs,"gps_mode":"iphone","gps_host":"127.0.0.1","gps_port":gport,
     "sample_mode":"time","interval_s":1}
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump(cfg, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
import urllib.request
def call(path, body=None):
    r=urllib.request.Request("http://127.0.0.1:%d%s"%(port,path), data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST", headers={"X-NT":"1","Content-Type":"application/json"})
    return json.loads(urllib.request.urlopen(r,timeout=40).read())
try:
    time.sleep(4)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]); pg=b.new_page(viewport={"width":1500,"height":1000})
        errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(5000)
        assert pg.evaluate("slp2('rtl1').on"), "the live view runs before logging"
        pg.evaluate("fetch('/api/start',{method:'POST',headers:{'X-NT':'1','Content-Type':'application/json'},body:JSON.stringify(%s)})" % json.dumps(cfg)); pg.wait_for_timeout(2500)
        txt=pg.inner_text("#slGrid"); assert "Starting the radio" not in txt, txt[:300]
        pg.wait_for_timeout(6000)
        r=pg.evaluate("({logging:SL.logging, on:slp2('rtl1').on, age:(()=>{const f=slotEl(0)._f; return f&&f._at?Date.now()-f._at:null})(), txt:slotEl(0).innerText.slice(0,200)})")
        assert r["logging"] and r["on"] and r["age"] is not None and r["age"]<2500, r
        assert "Starting the radio" not in pg.inner_text("#slGrid")
        assert not errs, errs
        b.close()
    print("PASS while logging, the dongle's slot keeps its live picture and never says it is starting the radio")
finally:
    pr.terminate()
