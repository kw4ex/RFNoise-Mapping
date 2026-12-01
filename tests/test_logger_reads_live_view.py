"""3.0.0d: the logger never opens a dongle. It asks the control panel, which reads the channel from the live view's own radio:
a channel inside the picture needs no retune, one outside gets one short retune, and the live view keeps streaming throughout."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
sys.path[:0]=[APP]
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
os.makedirs(data+"/Settings",exist_ok=True)
chs=[{"mhz":"100.1","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"WFM"}]
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":False,"use_rtl":True,"use_sdrplay":False,"channels":chs}, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
import urllib.request
def post(path, body):
    r=urllib.request.Request("http://127.0.0.1:%d%s"%(port,path), data=json.dumps(body).encode(), method="POST", headers={"X-NT":"1","Content-Type":"application/json"})
    return json.loads(urllib.request.urlopen(r,timeout=30).read())
def get(path):
    return json.loads(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d%s"%(port,path),headers={"X-NT":"1"}),timeout=10).read())
try:
    time.sleep(4)
    post("/api/pan/start", {"radio":"rtl1","center":100.1e6,"tune":100.1e6,"mode":"WFM","bw":200000,"gain_db":20})
    time.sleep(2)
    os.environ["NT_PANEL"]="http://127.0.0.1:%d"%port
    import nt_logger as RL
    assert RL.panel_owns_radios()
    r=RL.RemoteRadio("rtl1","RTL-SDR 1 (live view)")
    seq0=get("/api/pan/frame?radio=rtl1&after=-1").get("seq",0)
    # inside the view (100.1 MHz carrier is 300 kHz above... the radio is centred on 100.1; 100.6 is inside the 2 MHz picture)
    a=r.measure(100.4e6, 20e3, 0, 0, {}); assert a==a and not r.retunes, (a, r.last_error)
    fr=r.last_frame(); assert fr and len(fr[2])==4096 and abs(fr[0]-100.1e6)<1, fr[:2]
    c0=r.measure(100.1e6, 20e3, 0, 0, {}); assert c0==c0 and not r.retunes, (c0, r.retunes)      # the channel the view is centred on needs no retune either
    # outside the view: one retune, and the live view is back where it was afterwards
    b=r.measure(103.0e6, 20e3, 0, 0, {}); assert b==b and r.retunes==1, (b, r.last_error, r.retunes)
    fr2=r.last_frame(); assert abs(fr2[0]-(103.0e6-200000))<1, fr2[:2]
    time.sleep(1.5)
    f=get("/api/pan/frame?radio=rtl1&after=-1")
    assert f.get("running") and f["seq"]>seq0+5 and abs(f.get("center",0)-100.1e6)<1, {k:f.get(k) for k in ("running","seq","center")}
    # a radio whose live view is not running gives a plain error, not a crash
    r2=RL.RemoteRadio("rtl2","x"); v=r2.measure(100e6,20e3,0,0,{}); assert v!=v and "not running" in r2.last_error, r2.last_error
    print("PASS the logger reads channels from the live view's radio (inside the picture: no retune; outside: one flagged retune); the live view kept streaming")
finally:
    pr.terminate()
