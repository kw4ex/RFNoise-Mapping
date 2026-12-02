"""3.0.0k: while logging waits for its next dot it does not keep asking the live view for readings (that slowed the radio and cut the sound).
3.0.0d: pressing Start logging with a dongle in a slot does not stop its live view and the logger does not open the dongle:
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
     "sample_mode":"time","interval_s":5}
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump(cfg, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
import urllib.request
def call(path, body=None):
    r=urllib.request.Request("http://127.0.0.1:%d%s"%(port,path), data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST", headers={"X-NT":"1","Content-Type":"application/json"})
    return json.loads(urllib.request.urlopen(r,timeout=40).read())
try:
    time.sleep(4)
    call("/api/start", cfg)                       # no live view was running: logging starts it for the dongle
    time.sleep(12)
    f=call("/api/pan/frame?radio=rtl1&after=-1"); assert f.get("running") and f["seq"]>20, {k:f.get(k) for k in ("running","seq","error")}
    s1=f["seq"]; time.sleep(1.5); s2=call("/api/pan/frame?radio=rtl1&after=-1")["seq"]; assert s2>s1+5, (s1,s2)
    st=call("/api/state") if False else None
    files=glob.glob(data+"/**/*.csv", recursive=True)
    rows=[]
    for fn in files:
        rows+=list(csv.reader(open(fn,errors="replace")))
    vals=[r for r in rows if len(r)>6 and r[0] not in ("time","timestamp")]
    n=call("/api/pan/frame?radio=rtl1&after=-1").get("measures")
    assert n is not None and n<=8, ("the logger asks the live view for far too many readings while it waits", n)
    assert len(vals)>=1, (files, rows[:3])
    print("sample rows:", [r[:9] for r in vals[:2]]); assert any("nan" not in ",".join(r).lower() for r in vals)
    call("/api/stop", {})
    time.sleep(2)
    f=call("/api/pan/frame?radio=rtl1&after=-1"); assert f.get("running"), "the live view must still be running after logging stops"
    print("PASS logging keeps the dongle's live view running; readings reach the file (%d rows); stopping logging leaves the view on"%len(vals))
finally:
    pr.terminate()
