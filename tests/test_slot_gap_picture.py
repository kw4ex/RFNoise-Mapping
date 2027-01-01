"""3.0.0zg: with an empty slot in front (Slot 1 and Slot 3 in use, Slot 2 empty) Slot 3's picture is published under the slot's own
number (2) and the page must look it up by that number, not by its place among the filled slots (1)."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.join(ROOT, "app"))
import numpy as np, nt_logger as RL
RL.PAN_FRAME["all"].clear()
chans = [{"mhz": 7.1875, "bw_khz": 5, "slot": 1}, {"mhz": 3.95, "bw_khz": 5, "slot": 3}]      # Slot 2 is empty
for k, c in enumerate(chans):
    RL.publish_spectrum(c["mhz"] * 1e6 - 1e5, 2e5, np.ones(64), c["mhz"] * 1e6, 5e3, -90.0, RL.slot_idx(c, k))
assert sorted(RL.PAN_FRAME["all"]) == [0, 2], sorted(RL.PAN_FRAME["all"])                    # keyed by the slot's own number
h = open(os.path.join(ROOT, "app", "panel.html")).read()
assert "c>=0?SL.byCh[i]:null" in h and "c>=0?SL.byCh[c]:null" not in h
# the page's own lookup, run in Node on the same rule
import subprocess, shutil
if shutil.which("node"):
    js = "const by={};[0,2].forEach(k=>by[k]=1);const filled=[true,false,true,false];const slotCh=i=>{if(!filled[i])return -1;let n=0;for(let k=0;k<i;k++)if(filled[k])n++;return n};" \
         "console.log(by[slotCh(2)]===undefined?'old rule misses':'old ok', by[2]===1?'new rule finds it':'new misses')"
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True).stdout.strip()
    assert out == "old rule misses new rule finds it", out
print("PASS a slot after an empty slot gets its picture")
