"""3.0.0t: a USB GPS with no fix is not described as a phone app."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import nt_logger as RL
u = RL.gps_nofix_message("serial:/dev/cu.usbserial-21340:9600")
assert "USB GPS" in u and "sky" in u and "5 to 15 minutes" in u and "phone" not in u and "Location Services" not in u, u
for spec in ("tcp:172.20.10.1:4123", "udp:4123"):
    t = RL.gps_nofix_message(spec); assert "Location Services" in t and "phone" in t, t
print("PASS USB GPS with no fix gets USB wording; phone apps keep the phone wording")
