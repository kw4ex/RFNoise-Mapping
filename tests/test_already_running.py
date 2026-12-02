"""3.0.0h: starting RFI Trail while it is already running asks what to do (here answered by NT_ALREADY_CHOICE instead of a window):
'show' leaves the running program alone, 'close' ends it and starts a new one on the same port. A program that is logging is never closed."""
import os, sys, time, subprocess, tempfile, socket, json, urllib.request
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); s=socket.socket(); s.bind(("127.0.0.1",0)); port=s.getsockname()[1]; s.close()
os.makedirs(data+"/Settings",exist_ok=True)
for p in (data+"/config.json",data+"/Settings/config.json"): json.dump({"token":"tok","practice":True}, open(p,"w"))
def start(choice=None):
    env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP)
    if choice: env["NT_ALREADY_CHOICE"]=choice
    return subprocess.Popen([sys.executable, APP+"/nt_app.py","--no-browser","--port",str(port)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=APP)
def ping():
    try: return json.loads(urllib.request.urlopen("http://127.0.0.1:%d/api/ping"%port,timeout=1).read())
    except Exception: return None
def wait_up():
    for _ in range(80):
        if ping(): return True
        time.sleep(0.25)
    return False
a=start(); assert wait_up()
b=start("show"); b.wait(timeout=20); assert b.returncode==0 and a.poll() is None and ping(), "show: the running program stays"
assert b"already running" in b.stdout.read()
c=start("close")
for _ in range(60):
    if a.poll() is not None: break
    time.sleep(0.25)
else: raise SystemExit("close: the first program did not end")
ok=wait_up(); assert ok and c.poll() is None, ("close: the new program must be serving", c.poll(), (c.stdout.read() if c.poll() is not None else b"")[-600:])
d=start("quit"); d.wait(timeout=40)
assert d.returncode==0, "quit: the new program must just exit"
for _ in range(40):
    if c.poll() is not None: break
    time.sleep(0.25)
assert c.poll() is not None and not ping(), "quit: the running program must be closed and nothing started"
print("PASS already running: 'show' leaves it alone; 'close' ends it and restarts; 'quit' ends it and starts nothing")
