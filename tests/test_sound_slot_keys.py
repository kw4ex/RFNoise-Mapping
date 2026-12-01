"""With an unusable slot in the middle (e.g. 148 MHz on an ANAN), the sound status must be keyed by SLOT number, as the page counts."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import nt_logger as RL
errs = []
r = RL.sound_by_slot([{"slot": 1}, {"slot": 2}, {"slot": 4}], {"2": {"listen": True}})
if list(r) != ["3"]: errs.append("gap case %s" % r)
r = RL.sound_by_slot([{"slot": 1}, {"slot": 2}], {"1": {"listen": True}})
if list(r) != ["1"]: errs.append("no-gap case %s" % r)
if RL.sound_by_slot([], {}) != {}: errs.append("empty")
print("PASS sound status keyed by slot number; errors: %s" % errs if not errs else "FAIL %s" % errs)
sys.exit(1 if errs else 0)
