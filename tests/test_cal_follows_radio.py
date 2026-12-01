"""3.0.0b: a calibration belongs to the radio, not the slot. Change it on one slot and every slot using that radio follows;
move a slot to another radio and it takes that radio's calibration. It is also saved (radio_cal) and used by the logger."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
os.makedirs(data+"/Settings",exist_ok=True)
chs=[{"mhz":"7.2","bw_khz":5,"cal_db":3,"radio":"sdrplay","mode":"AM"},{"mhz":"100.1","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"WFM"},
     {"mhz":"7.3","bw_khz":5,"cal_db":0,"radio":"sdrplay","mode":"AM"},{"mhz":"","bw_khz":5,"cal_db":0,"radio":"auto"}]
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":True,"use_rtl":True,"use_sdrplay":True,"channels":chs}, open(p,"w"))
env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
def cc(pg): return pg.evaluate("[...document.querySelectorAll('.cc')].map(e=>+e.value)")
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]); pg=b.new_page(viewport={"width":1500,"height":1000})
        errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(4000)
        # the old file had 3 dB on slot 1 (SDRplay): slot 3 uses the same radio, so it reads 3 too; the dongle has its own
        pg.evaluate("chEdited()"); pg.wait_for_timeout(300)
        v=cc(pg); assert v[0]==3 and v[2]==3 and v[1]==0, v
        # 1. change slot 3: slot 1 follows (same radio), the dongle does not
        pg.evaluate("(()=>{const e=document.querySelectorAll('.cc')[2]; e.value=5; chEdited()})()"); pg.wait_for_timeout(300)
        v=cc(pg); assert v[0]==5 and v[2]==5 and v[1]==0, v
        # 2. move slot 2 (the dongle) to the SDRplay: it takes the SDRplay's calibration
        pg.evaluate("(()=>{const r=document.querySelectorAll('.cr')[1]; r.value='sdrplay'; chEdited()})()"); pg.wait_for_timeout(300)
        v=cc(pg); assert v[1]==5, v
        # 3. and back to the dongle: its own value (0) returns, the SDRplay keeps 5
        pg.evaluate("(()=>{const r=document.querySelectorAll('.cr')[1]; r.value='rtl1'; chEdited()})()"); pg.wait_for_timeout(300)
        v=cc(pg); assert v[1]==0 and v[0]==5 and v[2]==5, v
        # 4. saved on the server per radio, and the slots carry the radio's value
        pg.wait_for_timeout(1500)
        cfg=json.load(open(data+"/Settings/config.json")) if "radio_cal" in json.load(open(data+"/Settings/config.json")) else json.load(open(data+"/config.json"))
        assert cfg["radio_cal"].get("sdrplay")==5 and cfg["radio_cal"].get("rtl1")==0, cfg.get("radio_cal")
        assert [c["cal_db"] for c in cfg["channels"][:3]]==[5,0,5], cfg["channels"]
        assert not errs, errs
        b.close()
    print("PASS calibration follows the radio: edits reach every slot on that radio, moving a slot adopts the new radio's calibration, saved per radio")
finally:
    pr.terminate()
