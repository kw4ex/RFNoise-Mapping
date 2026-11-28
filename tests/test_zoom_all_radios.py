"""2.0.0j: the zoom control shows for every radio that has a picture (not only Flex/Hermes), its + / - work, and the swipe direction can be reversed in Settings."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
chs=[{"mhz":"7.1","bw_khz":5,"cal_db":0,"radio":"sdrplay","mode":"AM"}]
os.makedirs(data+"/Settings",exist_ok=True)
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":True,"use_sdrplay":True,"channels":chs}, open(p,"w"))
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
errs=[]
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg=b.new_page(viewport={"width":1400,"height":1000}); pg.on("pageerror",lambda e:errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); time.sleep(2)
        pg.evaluate("(()=>{const d=document.querySelector('.slbox'); d.classList.remove('empty'); d.dataset.rad='sdrplay'; d.dataset.frame='1'; d.dataset.flex='';})()")
        vis=pg.evaluate("(()=>{const d=document.querySelector('.slbox'); const z=d.querySelector('.zoomsp'); const cs=e=>getComputedStyle(e).display; return {zoom:cs(z), ctr:cs(d.querySelector('.slCtr')), keep:cs(d.querySelector('.zoomsp .chk'))}})()")
        assert vis["zoom"]!="none" and vis["ctr"]=="none" and vis["keep"]=="none", vis
        z0=pg.evaluate("slp(0).zoom||1"); pg.evaluate("flexZoomBy(0,2)"); z1=pg.evaluate("slp(0).zoom"); pg.evaluate("flexZoomBy(0,-2)"); z2=pg.evaluate("slp(0).zoom")
        assert z1>z0 and abs(z2-z0)<1e-6, (z0,z1,z2)
        # a SDRplay picture really narrows when zoomed (it used to ignore the zoom)
        pg.evaluate("""(()=>{const n=1024, a=new Uint8Array(n).fill(60); a[512]=200; window.__f={seq:1,center:7.1e6,rate:2e6,tune:7.1e6,bw:5000,db_lo:-120,db_hi:0,spec:btoa(String.fromCharCode(...a)),sdr:true,radio:'sdrplay',smeter:-90}; slDraw(0,window.__f,true);})()""")
        sp0=pg.evaluate("document.querySelector('.slbox .slsp')._map.span"); pg.evaluate("flexZoomBy(0,4)"); sp1=pg.evaluate("document.querySelector('.slbox .slsp')._map.span")
        assert sp1<sp0*0.3, (sp0,sp1); pg.evaluate("flexZoomBy(0,-4)")
        # swipe direction: with the setting ON, a swipe up (deltaY>0 on a Mac) raises the frequency
        pg.evaluate("wheelRevSet(true)"); up=pg.evaluate("wheelDir({deltaY:50})"); dn=pg.evaluate("wheelDir({deltaY:-50})"); assert up==1 and dn==-1,(up,dn)
        pg.evaluate("wheelRevSet(false)"); assert pg.evaluate("wheelDir({deltaY:50})")==-1
        assert pg.evaluate("!!document.getElementById('wheelRev')")
        b.close()
    print("PASS zoom for every picture radio; swipe direction setting; errors:",errs); assert not errs
finally: pr.terminate()
