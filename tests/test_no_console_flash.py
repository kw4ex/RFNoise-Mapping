"""3.0.0h: on Windows every helper command starts with no console window (CREATE_NO_WINDOW), unless the call chose its own flags.
Checked here by pretending to be Windows and watching the flags passed on."""
import sys, subprocess, importlib, types
sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "app"))
seen = []
orig = subprocess.Popen.__init__
def spy(self, *a, **kw):
    seen.append(kw.get("creationflags"))
    kw.pop("creationflags", None)                      # (this is not Windows: the real call must not get the flag)
    orig(self, *a, **kw)
subprocess.Popen.__init__ = spy
real = sys.platform
sys.platform = "win32"
import nt_common as C
sys.platform = real
assert C.IS_WIN
subprocess.run([sys.executable, "-c", "pass"])
subprocess.run([sys.executable, "-c", "pass"], creationflags=0x8)
assert seen == [0x08000000, 0x8], seen
print("PASS windows helper commands start with no console window; explicit flags are kept")
