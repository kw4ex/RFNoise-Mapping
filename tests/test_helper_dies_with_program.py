"""3.0.0g: a radio helper never outlives its program. (1) If the program is killed, its helper ends by itself within seconds.
(2) A helper left behind (its program gone) is ended by the next start-up. (3) A helper of a program still running is left alone."""
import os, sys, time, subprocess, tempfile, signal
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
data=tempfile.mkdtemp(); env=dict(os.environ,NT_DATA=data,PYTHONPATH=APP+os.pathsep+ROOT+"/tests/fake_soapy")
child='''
import sys,time
sys.path.insert(0,%r)
import panadapter as P
if __name__=="__main__":
    s=P.ProcSource("rtl",dict(center=100.1e6,rate=2000000,radio="rtl1",gain_db=20)); s.read(40000)
    print(s.proc.pid, flush=True); time.sleep(300)
''' % APP
open(data+"/par.py","w").write(child)
def alive(pid):
    try: os.kill(pid,0); return True
    except ProcessLookupError: return False
par=subprocess.Popen([sys.executable,data+"/par.py"],env=env,stdout=subprocess.PIPE,cwd=APP)
hp=int(par.stdout.readline()); assert alive(hp)
os.kill(par.pid,signal.SIGKILL); par.wait()                 # the program is killed: no chance to clean up
for _ in range(100):
    if not alive(hp): break
    time.sleep(0.1)
else: raise SystemExit("the helper survived its program")
# (2) a leftover helper whose program is gone is ended at start-up: fake one with a pid file
sys.path[:0]=[APP]; os.environ["NT_DATA"]=data
import panadapter as P, nt_log as L
lo=subprocess.Popen([sys.executable,"-c","import time;time.sleep(120)"])
open(P._pid_file("rtl9"),"w").write("%d %d" % (lo.pid, 99999999))
P.kill_stale_helpers(); time.sleep(0.5)
assert lo.poll() is not None, "a leftover helper must be ended"
# (3) one whose program is alive is not touched
lo2=subprocess.Popen([sys.executable,"-c","import time;time.sleep(120)"]); ow=subprocess.Popen([sys.executable,"-c","import time;time.sleep(120)"])
open(P._pid_file("rtl8"),"w").write("%d %d" % (lo2.pid, ow.pid))
P.kill_stale_helpers(); time.sleep(0.3)
assert lo2.poll() is None, "a helper whose program still runs must be left alone"
lo2.kill(); ow.kill()
print("PASS a helper ends when its program is killed; a left-behind helper is ended at start-up; a live program's helper is left alone")
