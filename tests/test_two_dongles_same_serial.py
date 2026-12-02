"""3.0.0l: two RTL-SDR dongles with the SAME serial number (every blank dongle says 00000001), one held open by another radio helper.
The driver leaves an open dongle out of its list, so the second slot used to say "only 1 dongle was found"."""
import os, sys, json, tempfile, glob
os.environ["NT_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import nt_common as C, nt_logger as RL, nt_log

OPEN = set()                                             # true positions the pretend driver sees as open
PHYS = [("00000001", "Generic RTL2832U OEM :: 00000001")] * 2

class Dev:                                               # the pretend radio library
    def __init__(self, args): self.args = dict(args)
    @staticmethod
    def enumerate(q):
        return [{"serial": s, "label": l} for i, (s, l) in enumerate(PHYS) if i not in OPEN]
class Fake: Device = Dev
C.find_soapy = lambda: (Fake, "")

def note(pid, pos, serial="00000001"):                  # a note written by another program's helper
    json.dump({"pid": pid, "serial": serial, "pos": pos}, open(os.path.join(nt_log.log_dir(), "rtl_held_%d_%s.json" % (pid, pos)), "w"))
def clear():
    for p in glob.glob(os.path.join(nt_log.log_dir(), "rtl_held_*.json")): os.remove(p)
other = os.getppid()                                     # a running program that is not this one

# 1. both free: two dongles, positions 0 and 1
clear(); OPEN.clear()
l, n = RL.rtl_list(); assert [d["pos"] for d in l] == [0, 1] and not any(d["held"] for d in l), l

# 2. the first is held by another helper: BOTH are still listed, the free one is RTL-SDR 2 and is not held
OPEN.add(0); note(other, 0)
l, n = RL.rtl_list()
assert len(l) == 2, ("the second dongle must be listed", l)
assert l[0]["held"] and l[0]["pos"] == 0 and not l[1]["held"] and l[1]["pos"] == 1, l

# 3. the second is held and the first is free: RTL-SDR 1 is the free one
clear(); OPEN.clear(); OPEN.add(1); note(other, 1)
l, n = RL.rtl_list()
assert len(l) == 2 and not l[0]["held"] and l[0]["pos"] == 0 and l[1]["held"] and l[1]["pos"] == 1, l

# 4. the helper holding one is gone: its note is ignored and removed
clear(); OPEN.clear(); note(2 ** 22 + 12345, 0)
l, n = RL.rtl_list()
assert len(l) == 2 and not any(d["held"] for d in l) and not glob.glob(os.path.join(nt_log.log_dir(), "rtl_held_*.json")), l

# 5. one dongle with its own serial, held: still listed once, unique serial
clear(); OPEN.clear(); PHYS[:] = [("A1", "dongle A")]; OPEN.add(0); note(other, 0, "A1")
l, n = RL.rtl_list(); assert len(l) == 1 and l[0]["held"], l

# 6. this program's own open dongle is allowed to be opened again (a live view that restarts)
clear(); OPEN.clear(); PHYS[:] = [("00000001", "x")] * 2
C._RTL_DEVICES.clear(); C._RTL_POS.clear()
C.rtl_device(Fake, {"driver": "rtlsdr", "rtl": "0"}, pos=0); OPEN.add(0)
l, n = RL.rtl_list()
assert len(l) == 2 and l[0]["held"] and l[0]["mine"] and not l[1]["held"], l
clear()
print("PASS two dongles with the same serial: both are listed when one is held by another helper")
