"""2.0.0q: a dongle can only be used by one slot (the others show 'in use by slot N' and cannot pick it); --allow-shared-radios removes the rule."""
import os, sys, json, time, subprocess, tempfile, socket
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
sys.path[:0]=[APP]; os.environ["NT_DATA"]=tempfile.mkdtemp()
import nt_app
chs=[{"mhz":"94.9","radio":"rtl1"},{"mhz":"7.2","radio":"anan"},{"mhz":"98.1","radio":"rtl1"},{"mhz":"99","radio":"rtl2"}]
out,moved=nt_app.one_slot_per_dongle(chs)
assert [c["radio"] for c in out]==["rtl1","anan","auto","rtl2"] and moved==[(3,"rtl1",1)], (out,moved)
nt_app.ALLOW_SHARED=True
out,moved=nt_app.one_slot_per_dongle(chs); assert out==chs and moved==[]
nt_app.ALLOW_SHARED=False
# the page
def run(extra):
    data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
    os.makedirs(data+"/Settings",exist_ok=True)
    for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":False,"use_rtl":True,"use_anan":False,"use_sdrplay":False,"channels":[{"mhz":"94.9","bw_khz":200,"cal_db":0,"radio":"rtl1","mode":"WFM"},{"mhz":"98.1","bw_khz":200,"cal_db":0,"radio":"auto","mode":"WFM"}]}, open(p,"w"))
    env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy",FAKE_SOAPY_N="2")
    pr=subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)]+extra, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
    from playwright.sync_api import sync_playwright
    try:
        time.sleep(4)
        with sync_playwright() as pw:
            b=pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]); pg=b.new_page(viewport={"width":1500,"height":1000})
            pg.goto("http://127.0.0.1:%d/?t=tok"%port); pg.wait_for_timeout(5000)
            r=pg.evaluate("(()=>{const s=rowEl('cr',1); const o=s.querySelector('option[value=rtl1]'); const own=rowEl('cr',0).querySelector('option[value=rtl1]'); return {t:o.textContent, dis:o.disabled, ownt:own.textContent, owndis:own.disabled, hdr:[...slotEl(1).querySelector('.slR').options].filter(x=>x.value==='rtl1').map(x=>x.textContent+'|'+x.disabled)}})()")
            b.close(); return r
    finally: pr.terminate()
r=run([]); assert r["dis"] and "in use by slot 1" in r["t"] and not r["owndis"] and r["ownt"]=="RTL-SDR 1" and r["hdr"]==["RTL-SDR 1 (in use by slot 1)|true"], r
r=run(["--allow-shared-radios"]); assert not r["dis"] and r["t"]=="RTL-SDR 1", r
print("PASS one slot per dongle (greyed out with the slot number); the testing start removes the rule")
