"""3.0.0v: on the Mac, Show in folder tries other ways when 'open -R' fails, and says why when nothing works."""
import os, sys, types
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.join(ROOT, "app"))
import nt_app as A
A.C.IS_MAC, A.C.IS_WIN = True, False
calls = []
def fake(results):
    def run(cmd, **kw):
        calls.append(cmd[:2]); rc, err = results.pop(0)
        return types.SimpleNamespace(returncode=rc, stdout="", stderr=err)
    return run
A.subprocess.run = fake([(1, "no way"), (0, "")])
assert A.open_path('/tmp/a "b".html', reveal=True) is True and calls[0][:2] == ["open", "-R"] and calls[1][0] == "osascript", calls
calls.clear(); A.subprocess.run = fake([(1, "not allowed"), (1, "Finder error"), (1, "bad")])
assert A.open_path("/tmp/a.html", reveal=True) is False and "bad" in A.OPEN_ERR, A.OPEN_ERR
calls.clear(); A.subprocess.run = fake([(0, "")])
assert A.open_path("/tmp", reveal=False) is True and calls == [["open", "/tmp"]], calls
print("PASS Show in folder falls back to Finder, then the folder, and reports why when it cannot")
