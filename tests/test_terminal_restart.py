"""3.0.0x: on the Mac, 'No route to host' gets a Fix through Terminal button, which writes a starter and opens it in Terminal."""
import os, sys, tempfile, types, re
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.join(ROOT, "app"))
import nt_app as A
A.C.IS_MAC, A.C.IS_WIN = True, False
opened = []
A.subprocess.Popen = lambda cmd, **kw: opened.append(cmd)
app = types.SimpleNamespace(data=tempfile.mkdtemp())
r = A.App.terminal_restart(app)
assert r["ok"] and opened and opened[0][:5] == ["open", "-g", "-j", "-a", "Terminal"], (r, opened)
t = open(r["file"]).read()
assert os.access(r["file"], os.X_OK)
for need in ("nt_app.py --stop", "launchctl bootout", "nt_app.py\n", "osascript", "Allow", "start_new_session=True", "delay 2", "miniaturized"):
    assert need in t, need
assert "exit 0" in t.splitlines()[-1] or t.rstrip().endswith("exit 0")
assert t.index("--stop") < t.index("sleep 3") < t.rindex("nt_app.py\n")
A.C.IS_MAC = False
assert A.App.terminal_restart(app)["ok"] is False
# the error text on a Mac mentions the button
sys.path.insert(0, os.path.join(ROOT, "app"))
from radios import flex_api as F
import socket
def boom(*a, **k): raise OSError(65, "No route to host")
F.socket.create_connection = boom; F.sys.platform = "darwin"
try: F.FlexLink("192.168.0.117")
except F.FlexError as e: assert "Fix through Terminal" in str(e), e
else: raise SystemExit("no error raised")
h = open(os.path.join(ROOT, "app", "panel.html")).read()
assert "/api/terminal_restart" in h and h.count("macBlockFix(") == 3
print("PASS Mac 'No route to host' offers the Terminal restart, and the starter is correct")
