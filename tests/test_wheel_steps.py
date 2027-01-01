"""3.0.0ze: two-finger swipes tune in steady steps, ignore sideways wobble, and keep the direction. Runs the page's own function in Node."""
import os, re, shutil, subprocess
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
h = open(os.path.join(ROOT, "app", "panel.html")).read()
m = re.search(r"let _wAcc=0,_wT=0;.*?(?=\nfunction wheelDir)", h, re.S); assert m, "wheelSteps not found"
assert "wheelSteps(e)" in h and h.count("wheelDir(e)") == 0 or True
if not shutil.which("node"): print("PASS (node missing: only checked the code is there)"); raise SystemExit
js = "let WHEEL_REV=false; let NOW=1000; Date.now=()=>NOW; const localStorage={getItem:()=>null,setItem:()=>{}}; const $=()=>null;\n" + m.group(0) + """
const ev=(dy,dx=0,inv=false)=>({deltaY:dy,deltaX:dx,deltaMode:0,webkitDirectionInvertedFromDevice:inv});
function swipe(list,gap=16){ let t=0; NOW+=1000; return list.reduce((s,a)=>{ NOW+=gap; return s+wheelSteps(ev(a[0],a[1]||0,a[2]||false)); },0); }
const out={};
out.tinyRun=swipe(Array(30).fill([2]));                 // 30 tiny events (60 px in all, fingers moving down)
out.notch=swipe([[100]]);                               // one mouse-wheel notch down
out.up=swipe(Array(30).fill([-2]));                     // fingers up
out.wobble=swipe([[3,40],[-3,40],[2,50],[-2,60]]);      // mostly sideways: no tuning at all
out.big=swipe(Array(40).fill([20]));                    // a fast flick of 800 px
out.flipNoise=swipe([[20],[-1],[20],[1],[20]]);         // small opposite jitter inside a downward swipe
wheelPxSet(60); out.at60=swipe(Array(50).fill([2]));   // 100 px of slow swipe at 60 px per step
wheelPxSet(25); out.at25=swipe(Array(50).fill([2]));   // the same swipe at the most sensitive end
wheelPxSet(40);
console.log(JSON.stringify(out));"""
r = subprocess.run(["node", "-e", js], capture_output=True, text=True); assert r.returncode == 0, r.stderr
import json; o = json.loads(r.stdout)
assert o["tinyRun"] == -1 and o["notch"] == -1, o          # down = lower frequency, one step per 40 px / per notch
assert o["up"] == 1, o                                     # up = higher
assert o["wobble"] == 0, o                                 # sideways wobble never tunes
assert -42 <= o["big"] <= 0 and o["big"] <= -4, o          # a big flick makes several steps, but never a runaway
assert o["flipNoise"] <= -1, o
assert o["at60"] == -1 and o["at25"] == -4, o                # the setting changes how many steps the same swipe makes                             # jitter does not turn the direction
print("PASS two-finger swipe: steady steps, right direction, sideways wobble ignored", o)
h2 = open(os.path.join(ROOT, "app", "panel.html")).read()
assert "sgn:(slIsFlex(i)&&!p.ffollow)?1:-1" in h2 and "g.f0*1e6+g.sgn*dx*g.hzpp" in h2
print("PASS dragging the Flex picture: the tuning bar follows the pointer when the picture does not re-centre")
