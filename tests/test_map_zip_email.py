"""3.0.0w: a map can be saved as a .zip, and the Email button can use the computer's usual email program or Gmail."""
import os, sys, json, time, socket, subprocess, tempfile, zipfile, io, types, urllib.request
APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"); sys.path.insert(0, APP)
data = tempfile.mkdtemp()
for d in ("Settings", "Maps", "Drives", "Exports"): os.makedirs(data + "/" + d, exist_ok=True)
for p in (data + "/config.json", data + "/Settings/config.json"): json.dump({"token": "tok", "practice": True}, open(p, "w"))
os.environ["NT_DATA"] = data
open(data + "/Maps/drive_20260101_000000_map.html", "w").write("<html><head><style></style></head><body>MAP</body></html>")

# 1. the email choices (nothing is really opened)
import nt_app as A
opened, runs = [], []
A.webbrowser.open = lambda u: opened.append(u)
A.open_path = lambda p, reveal=False: opened.append("REVEAL " + p) or True
A.subprocess.run = lambda cmd, **k: runs.append(cmd[0]) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
A.C.IS_MAC, A.C.IS_WIN = True, False
f = "drive_20260101_000000_map.html"
r = A.APP.email(f, "a@b.com", True, method="gmail")
assert opened[0].startswith("https://mail.google.com/") and "a%40b.com" in opened[0] and any(o.startswith("REVEAL") and o.endswith(".zip") for o in opened), opened
assert not runs and r["method"] == "fallback" and "Gmail" in r["message"], (runs, r)
opened.clear(); r = A.APP.email(f, "", False, method="default")
assert opened[0].startswith("mailto:") and any(o.endswith("_map.html") for o in opened[1:]) and not runs and "drag" in r["message"], (opened, r)
opened.clear(); r = A.APP.email(f, "", True, method="auto")
assert runs == ["osascript"] and r["method"] == "mail-app" and not opened, (runs, opened, r)
z = zipfile.ZipFile(A.APP.exports_dir + "/drive_20260101_000000_map.zip"); assert z.namelist() == [f]

# 2. the real program: the zip download, and the page has the new controls
s = socket.socket(); s.bind(("127.0.0.1", 0)); web = s.getsockname()[1]; s.close()
env = dict(os.environ, NT_DATA=data, PYTHONPATH=APP)
pr = subprocess.Popen([sys.executable, APP + "/nt_app.py", "--no-browser", "--port", str(web)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
try:
    time.sleep(4)
    base = "http://127.0.0.1:%d" % web
    rs = urllib.request.urlopen(base + "/maps/" + f + "?zip=1&t=tok")
    assert rs.headers["Content-Type"] == "application/zip" and "drive_20260101_000000_map.zip" in rs.headers["Content-Disposition"], dict(rs.headers)
    zz = zipfile.ZipFile(io.BytesIO(rs.read())); assert zz.namelist() == [f] and b"MAP" in zz.read(f)
    page = urllib.request.urlopen(base + "/?t=tok").read().decode()
    assert 'id="emMethod"' in page and "Save as .zip" in page and "Gmail in my web browser" in page
    api = lambda path, body: json.loads(urllib.request.urlopen(urllib.request.Request(base + path + "?t=tok", json.dumps(body).encode(), {"Content-Type": "application/json", "X-NT": "1"})).read())
    api("/api/config", {"email_method": "gmail"})
    assert json.load(open(data + "/Settings/config.json")).get("email_method") == "gmail" or json.load(open(data + "/config.json")).get("email_method") == "gmail"
finally:
    pr.terminate()
print("PASS maps save as .zip; Email can use Apple Mail/Outlook, the default email program or Gmail, and remembers the choice")
