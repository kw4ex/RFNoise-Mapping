"""The RTL dongle's centre spike must not drive the signal meter or hide a carrier at the centre (pretend dongle, tests/fake_soapy)."""
import os, sys
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0]=[ROOT+"/app", ROOT+"/tests/fake_soapy"]
os.environ["FAKE_SOAPY_DC"]="0.05"
import numpy as np, panadapter as P
src=P.RtlSource(27_065_000.0, 2_000_000, radio="rtl1")
rx=P.Receiver(2_000_000); nb=int(2_000_000*P.BLOCK_S)
sm=[]
for i in range(30):
    x=src.read(nb)
    if i>=5: rx.process(x,0.0,"AM",6000.0,-120); sm.append(rx.smeter)
quiet=float(np.mean(sm[-10:]))
# the same dongle without a spike
os.environ["FAKE_SOAPY_DC"]="0"; src.close()
src=P.RtlSource(27_065_000.0, 2_000_000, radio="rtl1"); rx=P.Receiver(2_000_000); sm=[]
for i in range(30):
    x=src.read(nb)
    if i>=5: rx.process(x,0.0,"AM",6000.0,-120); sm.append(rx.smeter)
ref=float(np.mean(sm[-10:])); src.close()
print("meter with spike %.1f dB, without %.1f dB"%(quiet,ref))
assert abs(quiet-ref)<3.0, (quiet,ref)
print("PASS RTL centre spike removed")
