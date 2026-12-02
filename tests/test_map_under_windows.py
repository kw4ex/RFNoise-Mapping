"""3.0.0j: the live map never shows through the Hardware window (its layers stay inside the map box)."""
import os, sys, json, time, subprocess, tempfile, socket
APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
data = tempfile.mkdtemp(); s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
for d in ("Settings", "Maps", "Drives"): os.makedirs(data + "/" + d, exist_ok=True)
for p in (data + "/config.json", data + "/Settings/config.json"): json.dump({"token": "tok", "practice": True}, open(p, "w"))
env = dict(os.environ, NT_DATA=data, PYTHONPATH=APP)
pr = subprocess.Popen([sys.executable, APP + "/nt_app.py", "--no-browser", "--port", str(port)], env=env,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
from playwright.sync_api import sync_playwright
try:
    time.sleep(4)
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = b.new_page(viewport={"width": 1400, "height": 900})
        pg.goto("http://127.0.0.1:%d/" % port); time.sleep(3)
        r = pg.evaluate("""async()=>{
          const m=document.getElementById('liveMap');
          const st=document.createElement('style'); st.textContent='#cTrack{display:block !important}'; document.head.appendChild(st);
          for(let e=m; e&&e!==document.body; e=e.parentElement){ if(getComputedStyle(e).display==='none') e.style.setProperty('display','block','important'); }
          await trInit(); await new Promise(r=>setTimeout(r,1500));
          m.scrollIntoView(); TR.map.invalidateSize(); await new Promise(r=>setTimeout(r,500));
          hwOpen();
          const b=m.getBoundingClientRect();
          const pts=[[.5,.5],[.2,.3],[.8,.7]].map(([x,y])=>document.elementFromPoint(b.left+b.width*x,b.top+b.height*y));
          const ch=[];for(let e=m;e;e=e.parentElement){const c=getComputedStyle(e);if(c.display==="none"||e.getBoundingClientRect().height===0)ch.push((e.id||e.className||e.tagName)+":"+c.display+":"+e.getBoundingClientRect().height);} return {ch, rect:[b.left,b.top,b.width,b.height], leaflet:m.classList.contains('leaflet-container'), allInHw: pts.every(e=>e&&e.closest('#hwWin'))};}""")
        b.close()
    assert r["leaflet"] and r["rect"][2] > 100, ("the real map did not load", r)
    assert r["allInHw"], ("the map shows through the Hardware window", r)
    print("PASS the map stays under the Hardware window")
finally:
    pr.terminate()
