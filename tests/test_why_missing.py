"""The 'why is my radio not found' sentences (no real USB needed)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import nt_common as C
E = C.explain_missing_radio
errs = []
def need(cond, msg):
    if not cond: errs.append(msg)
need("does not see an RTL-SDR" in E("rtl", []), "rtl none")
need("wrong driver" in E("rtl", [("USB\\VID_0BDA&PID_2838\\00000001", "OK", "dvb_usb")]) and "Zadig" in E("rtl", [("USB\\VID_0BDA&PID_2838\\1", "OK", "")]), "rtl wrong driver")
need("driver is right" in E("rtl", [("USB\\VID_0BDA&PID_2838\\1", "OK", "WinUSB")]), "rtl good driver")
need("does not see an SDRplay" in E("sdrplay", [("USB\\VID_0BDA&PID_2838\\1", "OK", "WinUSB")]), "sdrplay none (rtl is not sdrplay)")
need("not running" in E("sdrplay", [("USB\\VID_1DF7&PID_3010\\1", "OK", "x")], False), "sdrplay service")
need("sees the SDRplay" in E("sdrplay", [("USB\\VID_1DF7&PID_3010\\1", "OK", "x")], True), "sdrplay ok")
need(C.why_radio_missing("rtl") == "" or C.IS_WIN, "non-windows empty")
print("PASS why-missing sentences; errors: %s" % errs if not errs else "FAIL %s" % errs)
sys.exit(1 if errs else 0)
