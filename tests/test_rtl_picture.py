"""2.0.0k: an RTL-SDR slot shows a live spectrum + waterfall, and its Zoom narrows the picture. Uses a pretend dongle (tests/fake_soapy)."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
chs=[{"mhz":"100.0","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"NFM"}]
os.makedirs(data+"/Settings",exist_ok=True)
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":False,"use_rtl":True,"use_sdrplay":False,"channels":chs}, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
errs=[]
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg=b.new_page(viewport={"width":1500,"height":1000}); pg.on("pageerror",lambda e:errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(6000)
        st=pg.evaluate("(()=>{const d=document.querySelector('.slbox'); const cs=e=>getComputedStyle(e).display; return {rad:d.dataset.rad, frame:d.dataset.frame, sp:cs(d.querySelector('.slsp')), wf:cs(d.querySelector('.slwf')), zoom:cs(d.querySelector('.zoomsp')), rate:d._f&&d._f.rate, n:d._f&&atob(d._f.spec).length}})()")
        assert st["rad"]=="rtl1" and st["frame"]=="1" and st["sp"]!="none" and st["wf"]!="none" and st["zoom"]!="none", st
        assert st["rate"]>=2_000_000 and st["n"]>=1024, st
        # the dongle is the live (listening) slot: Band view, Live button, audio spectrum, and sound come from the live-view engine
        lv=pg.evaluate("(()=>{const d=document.querySelector('.slbox'); const cs=e=>getComputedStyle(e).display; return {pan:d.dataset.pan, band:cs(d.querySelector('.slPopB.sdonly')), live:cs(d.querySelector('.slLive')), isLive:d.querySelector('.slLive').classList.contains('on'), aspec:!!(d._f&&d._f.aspec), sdr:!!(d._f&&d._f.sdr), radio:d._f&&d._f.radio, span:+d.querySelector('.slSpanS').max}})()")
        assert lv["pan"]=="1" and lv["band"]!="none" and lv["aspec"] and lv["sdr"] and lv["radio"]=="rtl1" and lv["span"]==3, lv
        au=pg.evaluate("fetch('/api/pan/audio?radio=rtl1&after=0',{headers:{'X-NT':'1'}}).then(r=>r.arrayBuffer()).then(b=>b.byteLength)"); assert au>1000, au
        # no endless "No radio is assigned" retries: the live view owns the only slot, so the slot preview is not asked to start
        assert pg.evaluate("slWanted()") is False
        n0=pg.evaluate("performance.getEntriesByType('resource').filter(e=>e.name.includes('/api/slices/start')).length"); assert n0<=1, n0
        # a width the dongle cannot do (500 kHz) is turned into one it can: the picture keeps running
        pg.evaluate("(()=>{const p=slp(0); p.prate=500000; slpSave(); slPanPost({rate:p.prate},'rtl1'); })()"); pg.wait_for_timeout(2500)
        r5=pg.evaluate("slotEl(0)._f.rate"); assert r5 in (250000,1000000,2000000), r5
        pg.evaluate("(()=>{const p=slp(0); p.prate=2000000; slpSave(); slPanPost({rate:p.prate},'rtl1'); })()"); pg.wait_for_timeout(2500)
        # the FM broadcast band is listened to in broadcast FM (narrow FM or AM would give a whistle); leaving the band restores the old mode
        pm1=pg.evaluate("slp(0).pmode"); assert pm1=="WFM", pm1
        pg.evaluate("slotTune(0,{mhz:'7.1'})"); pg.wait_for_timeout(2500); pm2=pg.evaluate("slp(0).pmode"); assert pm2=="NFM", pm2
        pg.evaluate("slotTune(0,{mhz:'100.0'})"); pg.wait_for_timeout(2500); assert pg.evaluate("slp(0).pmode")=="WFM"
        s0=pg.evaluate("document.querySelector('.slbox .slsp')._map.span")
        pg.evaluate("flexZoomBy(0,4)"); pg.wait_for_timeout(800)
        s1=pg.evaluate("document.querySelector('.slbox .slsp')._map.span")
        assert s1<s0*0.3, (s0,s1)
        # the picture keeps moving (new frames arrive)
        q0=pg.evaluate("document.querySelector('.slbox')._f.seq"); pg.wait_for_timeout(1500); q1=pg.evaluate("document.querySelector('.slbox')._f.seq")
        assert q1>q0, (q0,q1)
        b.close()
    print("PASS RTL slot: spectrum + waterfall + zoom (%.0f -> %.0f Hz shown); errors:"%(s0,s1),errs); assert not errs
finally: pr.terminate()
