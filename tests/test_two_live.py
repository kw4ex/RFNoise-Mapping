"""2.0.0k: every radio has its own live view, so two RTL dongles (and the SDRplay) are live and can play sound at the same moment.
Two pretend dongles; slot 3 shares dongle 1 and so is not live until its Live button is pressed."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
chs=[{"mhz":"100.0","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"NFM"},{"mhz":"7.1","bw_khz":5,"cal_db":0,"radio":"rtl2","mode":"AM"},{"mhz":"100.3","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"NFM"}]
os.makedirs(data+"/Settings",exist_ok=True)
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":False,"use_rtl":True,"use_sdrplay":False,"channels":chs}, open(p,"w"))
env=dict(os.environ,NT_DATA=data,FAKE_SOAPY_N="2",PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port),"--allow-shared-radios"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
errs=[]
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg=b.new_page(viewport={"width":1500,"height":1300}); pg.on("pageerror",lambda e:errs.append(str(e)))
        pg.on("response",lambda r: errs.append("%d %s"%(r.status,r.url)) if r.status>=400 else None)
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(8000)
        st=pg.evaluate("[0,1,2].map(i=>{const d=slotEl(i); return {pan:d.dataset.pan, live:slLiveOf(radOf(i))===i, seq:d._f&&d._f.seq, radio:d._f&&d._f.radio}})")
        assert st[0]["live"] and st[1]["live"] and not st[2]["live"], st
        assert st[0]["seq"] and st[1]["seq"] and st[0]["radio"]=="rtl1" and st[1]["radio"]=="rtl2", st
        # both radios deliver sound at the same time
        a1=pg.evaluate("fetch('/api/pan/audio?radio=rtl1&after=0',{headers:{'X-NT':'1'}}).then(r=>r.arrayBuffer()).then(b=>b.byteLength)")
        a2=pg.evaluate("fetch('/api/pan/audio?radio=rtl2&after=0',{headers:{'X-NT':'1'}}).then(r=>r.arrayBuffer()).then(b=>b.byteLength)")
        assert a1>1000 and a2>1000, (a1,a2)
        # the pictures keep moving on both
        q0=pg.evaluate("[slotEl(0)._f.seq,slotEl(1)._f.seq]"); pg.wait_for_timeout(1500); q1=pg.evaluate("[slotEl(0)._f.seq,slotEl(1)._f.seq]")
        assert q1[0]>q0[0] and q1[1]>q0[1], (q0,q1)
        # slot 3 shares dongle 1: Live moves dongle 1's live view to it
        vis=pg.evaluate("(()=>{const d=slotEl(0), cs=e=>getComputedStyle(e).display; return {vol:cs(d.querySelector('.slVol')), mute:cs(d.querySelector('.slMute')), rec:cs(d.querySelector('.slsRec')), live:cs(d.querySelector('.slLive')), nosnd:d.querySelector('.slsnd').classList.contains('nosnd')}})()")
        assert vis["vol"]!="none" and vis["mute"]!="none" and vis["rec"]!="none" and vis["live"]=="none" and not vis["nosnd"], vis
        pg.locator(".slbox").nth(2).locator(".slt").click(); pg.wait_for_timeout(5000)      # touching slot 3 switches dongle 1 to it, no button
        st2=pg.evaluate("[0,1,2].map(i=>slLiveOf(radOf(i))===i)"); assert st2==[False,True,True], st2
        f3=pg.evaluate("slotEl(2)._f&&slotEl(2)._f.radio"); assert f3=="rtl1", f3
        b.close()
    print("PASS two dongles live at once (pictures + sound); errors:",errs); assert not errs
finally: pr.terminate()
