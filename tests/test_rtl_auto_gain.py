"""2.0.0t: dongle gain. Auto is done by the program (it backs off when the dongle overloads and shows the gain it chose), Find best gain picks the
highest gain that does not overload, and a plain advice line follows the raw level. Uses the pretend dongle (tests/fake_soapy): its signals grow with the gain."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
sys.path[:0]=[APP]
import panadapter as P
assert P.auto_gain_step(0.99,30)==26 and P.auto_gain_step(0.85,30)==29 and P.auto_gain_step(0.5,30)==30 and P.auto_gain_step(0.1,30)==31 and P.auto_gain_step(0.1,49)==49
assert P.best_gain([(0,.01,0),(10,.1,0),(20,.5,0),(30,.9,0.01)])==20 and P.best_gain([(0,.9,0.1)])==0
assert [P.gain_advice(a,0,30)[0] for a in (0.99,0.85,0.5,0.05)]==["bad","warn","ok","low"]
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
os.makedirs(data+"/Settings",exist_ok=True); log=data+"/soapy.log"
chs=[{"mhz":"100.1","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"WFM"}]
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":False,"use_rtl":True,"use_sdrplay":False,"channels":chs,"rtl_gain_db":{"rtl1":46}}, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy",FAKE_SOAPY_LOG=log)
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=open("/tmp/app_err.txt","w"), cwd=APP)
from playwright.sync_api import sync_playwright
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]); pg=b.new_page(viewport={"width":1500,"height":1000})
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(5000)
        pg.evaluate("slotEl(0).querySelector('.slPopB[data-pop=gain]').click()"); pg.wait_for_timeout(500)
        r=pg.evaluate("(()=>{const d=slotEl(0); return {vis:d.querySelector('.gRtlAuto').offsetParent!==null, find:d.querySelector('.gRtlFind').offsetParent!==null, adv:d.querySelector('.gRtlAdv').textContent, A:d._f&&d._f.adv}})()")
        assert r["vis"] and r["find"], r
        assert r["A"] and r["A"]["state"]=="bad" and "Overload" in r["adv"], r          # 46 dB overloads the pretend dongle
        # Auto: starts at 46, the program backs off until the dongle no longer overloads, and shows the number it chose
        pg.evaluate("(()=>{const a=slotEl(0).querySelector('.gRtlAuto'); a.checked=true; a.dispatchEvent(new Event('change',{bubbles:true}))})()"); pg.wait_for_timeout(5000)
        r=pg.evaluate("(()=>{const d=slotEl(0); return {A:d._f.adv, txt:d.querySelector('.gRtlAdv').textContent, dis:d.querySelector('.gRtlS').disabled, val:d.querySelector('.gRtlS').value}})()")
        assert r["A"]["auto"] and r["A"]["gain"]<46 and r["dis"] and "Auto is using" in r["txt"] and int(r["val"])==round(r["A"]["gain"]), r
        pg.evaluate("(()=>{const a=slotEl(0).querySelector('.gRtlAuto'); a.checked=false; a.dispatchEvent(new Event('change',{bubbles:true}))})()"); pg.wait_for_timeout(1500)
        # Find best gain
        pg.evaluate("slotEl(0).querySelector('.gRtlFind').click()"); pg.wait_for_timeout(300)
        msg=pg.evaluate("slotEl(0).querySelector('.gRtlFind').textContent"); assert "Finding the best gain" in msg, msg
        pg.wait_for_timeout(5000)
        r=pg.evaluate("(()=>{const d=slotEl(0); return {val:+d.querySelector('.gRtlS').value, res:d.querySelector('.gRtlRes').textContent, A:d._f.adv, btn:d.querySelector('.gRtlFind').textContent, auto:d.querySelector('.gRtlAuto').checked}})()")
        assert 25<=r["val"]<=35 and "Best gain" in r["res"] and r["A"]["state"]=="ok" and r["btn"]=="Find best gain" and not r["auto"], r
        b.close()
finally: pr.terminate()
print("PASS dongle gain: Auto backs off and shows its gain, Find best gain picks a safe gain, the advice line follows the level")
