"""3.0.0l: if the control panel is killed while logging, the logger ends by itself and its file is kept (it does not run on alone).
(setup as in test_logging_keeps_live_view)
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
     "sample_mode":"time","interval_s":1}
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump(cfg, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
import urllib.request
def call(path, body=None):
    r=urllib.request.Request("http://127.0.0.1:%d%s"%(port,path), data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST", headers={"X-NT":"1","Content-Type":"application/json"})
    return json.loads(urllib.request.urlopen(r,timeout=40).read())
def my_loggers():
    out=[]
    for d in os.listdir("/proc"):
        if not d.isdigit(): continue
        try:
            cmd=open("/proc/%s/cmdline"%d,"rb").read().decode(errors="replace")
            env=open("/proc/%s/environ"%d,"rb").read().decode(errors="replace")
        except Exception: continue
        if "nt_logger.py" in cmd and ("NT_DATA="+data) in env.split("\0"): out.append(int(d))
    return out
try:
    time.sleep(4)
    call("/api/start", cfg)
    time.sleep(9)
    assert my_loggers(), "the logger should be running"
    pr.kill(); pr.wait()                          # the control panel dies hard
    for _ in range(80):
        if not my_loggers(): break
        time.sleep(0.5)
    else:
        raise AssertionError("the logger is still running with no control panel")
    files=glob.glob(data+"/**/*.csv", recursive=True)
    assert files and sum(1 for _ in open(files[0], errors="replace"))>=2, ("the file must be kept with readings", files)
    print("PASS the logger ends by itself when the control panel is gone, and its file is kept")
finally:
    try: pr.kill()
    except Exception: pass
    for p in my_loggers(): os.kill(p, 9)
