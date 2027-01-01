"""3.0.0zg: on the Mac the program restarts itself through Terminal by itself when macOS blocks the local network - once, never in a loop."""
import os, sys, tempfile, types
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.join(ROOT, "app"))
import nt_app as A
A.C.IS_MAC, A.C.IS_WIN = True, False
opened = []
A.subprocess.Popen = lambda cmd, **kw: opened.append(cmd)
os.environ.pop("NT_VIA_TERMINAL", None)
def mk(cfg=None):
    d = tempfile.mkdtemp(); a = types.SimpleNamespace(data=d, settings_dir=d, cfg=cfg or {}, AUTO_FIX_NOTE=A.App.AUTO_FIX_NOTE)
    a.terminal_restart = lambda: A.App.terminal_restart(a); return a
ERR = "Could not connect to the Flex at 192.168.0.117 ([Errno 65] No route to host). Check the address"
a = mk()
assert "automatically" in A.App.auto_terminal_fix(a, ERR) and len(opened) == 1          # first time: restarts
assert A.App.auto_terminal_fix(a, ERR) == "" and len(opened) == 1                       # again in the same run: no loop
assert "export NT_VIA_TERMINAL=1" in open(os.path.join(a.data, "Start_RFI_Trail_in_Terminal.command")).read()
assert A.App.auto_terminal_fix(mk(), "Some other error") == ""                          # unrelated errors are left alone
assert A.App.auto_terminal_fix(mk({"auto_terminal_fix": False}), ERR) == ""             # can be switched off
os.environ["NT_VIA_TERMINAL"] = "1"
assert A.App.auto_terminal_fix(mk(), ERR) == ""                                         # already in Terminal: a real address problem
del os.environ["NT_VIA_TERMINAL"]
# quit and started again later from the icon (a new run, the old stamp is over a minute old): it restarts through Terminal again
import time
b = mk(); open(os.path.join(b.settings_dir, "auto_terminal_fix.txt"), "w").write(str(time.time() - 120)); n0 = len(opened)
assert "automatically" in A.App.auto_terminal_fix(b, ERR) and len(opened) == n0 + 1
c = mk(); open(os.path.join(c.settings_dir, "auto_terminal_fix.txt"), "w").write(str(time.time() - 5)); n1 = len(opened)
assert A.App.auto_terminal_fix(c, ERR) == "" and len(opened) == n1                      # another copy within a minute: no loop
A.C.IS_MAC = True; n = len(opened)
A.C.IS_MAC = False
assert A.App.auto_terminal_fix(mk(), ERR) == "" and len(opened) == n                    # never off the Mac
h = open(os.path.join(ROOT, "app", "panel.html")).read()
assert "Restarting through Terminal automatically" in h and "_macAutoReload" in h
print("PASS automatic Terminal restart: once for each start, not in a loop, Mac only, can be switched off")

# 3.0.0zg: at start-up the program checks the Flex BEFORE opening the page, so the person sees one clean start
import socket
def mk2(cfg):
    a = mk(cfg); a.local_network_blocked = lambda: A.App.local_network_blocked(a)
    a.auto_terminal_fix = lambda m: A.App.auto_terminal_fix(a, m); return a
cfg = {"cat_radios": [{"model": "flex6300", "port": "192.168.0.117"}]}
real = socket.create_connection
def refuse(*a, **k): raise OSError(65, "No route to host")
A.socket.create_connection = refuse; A.C.IS_MAC = True; n = len(opened)
b = mk2(cfg); assert "Errno 65" in A.App.local_network_blocked(b)
b2 = mk2(cfg); b2.local_network_blocked = lambda: A.App.local_network_blocked(b2)
assert A.App.startup_terminal_restart(b2) is True and len(opened) == n + 1              # blocked: restarts, page is not opened
assert A.App.startup_terminal_restart(b2) is False                                      # same run: never twice
class Ok:
    def close(self): pass
A.socket.create_connection = lambda *a, **k: Ok()
assert A.App.startup_terminal_restart(mk2(cfg)) is False                                # reachable: normal start, page opens
A.socket.create_connection = refuse
assert A.App.startup_terminal_restart(mk2({"cat_radios": [{"model": "ic7300", "port": "/dev/tty"}]})) is False   # no Flex set up: nothing to check
os.environ["NT_VIA_TERMINAL"] = "1"; assert A.App.startup_terminal_restart(mk2(cfg)) is False; del os.environ["NT_VIA_TERMINAL"]
A.socket.create_connection = real
assert "startup_terminal_restart()" in open(os.path.join(ROOT, "app", "nt_app.py")).read()
print("PASS start-up check: a blocked Mac restarts through Terminal before any page opens")
