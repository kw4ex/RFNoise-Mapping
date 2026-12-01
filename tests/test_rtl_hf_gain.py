"""2.0.0u: below 24 MHz a dongle is heard by direct sampling, which bypasses its tuner: the gain slider does nothing there. Auto does not chase it, Find best gain
says so, and the advice line explains (instead of showing a gain that means nothing)."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
os.makedirs(data+"/Settings",exist_ok=True)
chs=[{"mhz":"7.1","bw_khz":5,"cal_db":0,"radio":"rtl1","mode":"AM"}]
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":False,"use_rtl":True,"use_sdrplay":False,"channels":chs,"rtl_gain_db":{"rtl1":30}}, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]); pg=b.new_page(viewport={"width":1500,"height":1000})
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(5000)
        pg.evaluate("slotEl(0).querySelector('.slPopB[data-pop=gain]').click()"); pg.wait_for_timeout(500)
        pg.evaluate("(()=>{const a=slotEl(0).querySelector('.gRtlAuto'); a.checked=true; a.dispatchEvent(new Event('change',{bubbles:true}))})()"); pg.wait_for_timeout(8000)
        r=pg.evaluate("(()=>{const d=slotEl(0); return {A:d._f.adv, txt:d.querySelector('.gRtlAdv').textContent}})()")
        assert r["A"]["state"]=="info" and r["A"].get("direct") and r["A"]["gain"]==30 and "direct sampling" in r["txt"], r      # Auto did not creep up to 49
        e=pg.evaluate("fetch('/api/pan/findgain',{method:'POST',headers:{'X-NT':'1','Content-Type':'application/json'},body:JSON.stringify({radio:'rtl1'})}).then(r=>r.json()).then(j=>JSON.stringify(j))")
        assert "direct sampling" in e and "nothing to find" in e, e
        b.close()
finally: pr.terminate()
print("PASS HF direct sampling: Auto does not chase a gain that does nothing, Find best gain explains, the advice line says why")
