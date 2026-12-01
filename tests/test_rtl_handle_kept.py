"""2.0.0u: the RTL-SDR dongle's device handle is opened once and kept, so stopping and restarting a live view never lets it go
(on Windows, letting it go crashed the whole program). Uses the pretend dongle (tests/fake_soapy)."""
import os, sys, time
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); APP=os.path.join(ROOT,"app")
sys.path[:0]=[APP, ROOT+"/tests/fake_soapy"]
os.environ["NT_DATA"]=__import__("tempfile").mkdtemp()
import panadapter as P
made=[]
import SoapySDR
orig=SoapySDR.Device.__init__
def spy(self,*a,**k):
    made.append(1); orig(self,*a,**k)
SoapySDR.Device.__init__=spy
ids=[]
for i in range(3):
    s=P.RtlSource(100e6,2_000_000,radio="rtl1",gain_db=20); ids.append(id(s.dev))
    s.read(40000); s.close(); time.sleep(0.05)
assert len(made)==1, made
assert len(set(ids))==1, ids
# the driver no longer lists an open dongle: the program must still find the one it holds
import nt_logger as RL
assert RL.rtl_list()[0] and RL.rtl_list()[0][0]["serial"]=="00000001", RL.rtl_list()
print("PASS the dongle handle is opened once and reused (%d open for 3 live views)"%len(made))
