"""
nt_common.py - small helpers shared by every part of RFI Trail.

  * where the program lives and where YOUR data lives
  * finding the SoapySDR radio library on Mac / Windows / Linux
"""
import glob
import os
import re
import sys

APP_NAME = "RFI Trail"
VERSION = "3.0.0zg"
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")

if IS_WIN:
    # 3.0.0h: on Windows, a helper command run by the program (tasklist, taskkill, powershell, the dongle check) opens a black console
    # window for a moment. Start every such command with no window, unless a call already chose its own start-up flags.
    import subprocess as _sp
    _orig_popen_init = _sp.Popen.__init__

    def _quiet_popen_init(self, *a, **kw):
        if not kw.get("creationflags"):
            kw["creationflags"] = 0x08000000                 # CREATE_NO_WINDOW
        _orig_popen_init(self, *a, **kw)
    if not getattr(_sp.Popen.__init__, "_rfi_quiet", False):
        _quiet_popen_init._rfi_quiet = True
        _sp.Popen.__init__ = _quiet_popen_init


def app_dir():
    """Folder holding the program files."""
    return os.path.dirname(os.path.abspath(__file__))


def install_dir():
    """
    The folder that holds app/ when installed by the Windows installer (C:\\RadioScripts\\RFI_Trail by
    default). It is recognised by a small marker file the installer writes there. None otherwise.
    """
    parent = os.path.dirname(app_dir())
    return parent if os.path.exists(os.path.join(parent, "rfitrail_install.flag")) else None


def data_dir():
    """
    Folder holding YOUR data (drives, maps, exports, backups, settings).
      * Windows installer: the same folder as the program (e.g. C:\\RadioScripts\\RFI_Trail)
      * Mac:               "RFI Trail" in your home folder (NOT Documents: macOS blocks programs from Documents)
    The NT_DATA variable overrides both (used for tests).
    """
    home = os.path.expanduser("~")
    default = os.path.join(home, APP_NAME) if IS_MAC else os.path.join(home, "Documents", APP_NAME)
    base = os.environ.get("NT_DATA") or install_dir() or default
    if base == default:                      # the earlier test version was called "Noise Trail": bring its data along (once)
        old = os.path.join(home, "Noise Trail") if IS_MAC else os.path.join(home, "Documents", "Noise Trail")
        try:
            if not os.path.exists(default) and os.path.isdir(old):
                os.rename(old, default)
        except Exception:
            pass
    for sub in ("Drives", "Maps", "Exports", "Backups", "Settings", "Recordings", "Logs"):
        os.makedirs(os.path.join(base, sub), exist_ok=True)
    if IS_MAC and base == default:          # carry settings over from the old Documents location, if it can be read
        new_cfg = os.path.join(base, "Settings", "config.json")
        old_cfg = os.path.join(home, "Documents", APP_NAME, "Settings", "config.json")
        try:
            if not os.path.exists(new_cfg) and os.path.exists(old_cfg):
                import shutil
                shutil.copyfile(old_cfg, new_cfg)
        except Exception:
            pass
    return base


def sub_dir(name):
    return os.path.join(data_dir(), name)


# ----------------------------------------------------------------------------
# Finding SoapySDR (the library that talks to the SDRplay)
# ----------------------------------------------------------------------------
def _candidate_dirs():
    dirs = []
    if IS_WIN:
        for root in filter(None, [os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                                  os.environ.get("SOAPY_SDR_ROOT")]):
            base = root if os.path.basename(root).lower() == "pothossdr" else os.path.join(root, "PothosSDR")
            dirs += [os.path.join(base, "lib", "site-packages"), os.path.join(base, "bin")]
            dirs += glob.glob(os.path.join(base, "lib", "python*", "site-packages"))
    elif IS_MAC:
        for pre in ("/opt/homebrew", "/usr/local", "/opt/local"):
            dirs += glob.glob(os.path.join(pre, "lib", "python3*", "site-packages"))
            dirs += glob.glob(os.path.join(pre, "lib", "python3*", "dist-packages"))
    else:
        dirs += glob.glob("/usr/lib/python3*/dist-packages") + glob.glob("/usr/local/lib/python3*/dist-packages")
    return [d for d in dirs if os.path.isdir(d)]


PRELOAD_NOTE = ""


def _pothos_root(d):
    """The PothosSDR folder (the one that holds both 'bin' and 'lib') above a site-packages folder."""
    p = d
    for _ in range(6):
        if os.path.isdir(os.path.join(p, "bin")) and os.path.isdir(os.path.join(p, "lib")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def _prepare_windows(d):
    """
    Windows only: let Python find the SoapySDR DLLs and the SDRplay plugin.
    PothosSDR's own folder must be named in SOAPY_SDR_ROOT (so the plugins are found), and its 'bin'
    folder and the SDRplay API folder must be on this program's search path.
    """
    root = _pothos_root(d)
    dirs = [d]
    if root:
        os.environ["SOAPY_SDR_ROOT"] = root
        dirs.append(os.path.join(root, "bin"))
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    api = os.path.join(pf, "SDRplay", "API", "x64" if sys.maxsize > 2 ** 32 else "x86")
    dirs.append(api)
    # Windows: load the helper DLLs ourselves, by full path, before SoapySDR looks for its plugins.
    # (Plugins are loaded with a plain LoadLibrary that ignores add_dll_directory; a DLL that is already
    # loaded in this program is found by name, so pre-loading them makes the plugins load.)
    if sys.platform == "win32":
        global PRELOAD_NOTE
        try:
            import ctypes
            bindir = os.path.join(root, "bin") if root else None
            try:
                if bindir and os.path.isdir(bindir):
                    ctypes.windll.kernel32.SetDllDirectoryW(bindir)
            except Exception:
                pass
            todo = []
            # Use the SDRplay API copy that ships inside PothosSDR\bin (the one its plugin was built with,
            # and the one SoapySDRUtil uses). Loading the newer system-wide copy first breaks the plugin.
            bin_api = os.path.join(bindir, "sdrplay_api.dll") if bindir else ""
            if bin_api and os.path.isfile(bin_api):
                todo.append(bin_api)
            elif os.path.isfile(os.path.join(api, "sdrplay_api.dll")):
                todo.append(os.path.join(api, "sdrplay_api.dll"))
            if bindir and os.path.isdir(bindir):
                todo += sorted(glob.glob(os.path.join(bindir, "*.dll")))
            failed = []
            for _ in range(3):                         # a few passes: some DLLs need others loaded first
                failed = []
                for full in todo:
                    try:
                        ctypes.WinDLL(full)
                    except OSError:
                        failed.append(os.path.basename(full))
                todo = [f for f in todo if os.path.basename(f) in failed]
                if not failed:
                    break
            PRELOAD_NOTE = ("Helper files that would not load: " + ", ".join(failed) + ". ") if failed else ""
            if not (bin_api and os.path.isfile(bin_api)) and not os.path.isfile(os.path.join(api, "sdrplay_api.dll")):
                PRELOAD_NOTE += "sdrplay_api.dll was not found in " + api + ". "
        except Exception as e:
            PRELOAD_NOTE = "Preload problem: " + str(e) + ". "
    current = os.environ.get("PATH", "").lower().split(os.pathsep)
    for extra in dirs:
        if not os.path.isdir(extra):
            continue
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(extra)
            except OSError:
                pass
        if extra.lower() not in current and len(os.environ.get("PATH", "")) + len(extra) < 30000:
            os.environ["PATH"] = extra + os.pathsep + os.environ.get("PATH", "")


def _quiet_soapy(soapy):
    """PothosSDR prints a harmless 'no VOLK config file' note; only real errors are shown from here on."""
    try:
        soapy.SoapySDR_setLogLevel(soapy.SOAPY_SDR_ERROR)
    except Exception:
        pass

def find_soapy():
    """
    Try to import SoapySDR. If it is not on Python's normal path, look in the usual
    install places (Homebrew on Mac, PothosSDR on Windows).
    Returns (module_or_None, plain_english_note).
    """
    first = ""
    if IS_WIN:      # set up the DLL search BEFORE the first import, even if Python can already see SoapySDR
        for d in _candidate_dirs():
            if glob.glob(os.path.join(d, "SoapySDR.py")) or glob.glob(os.path.join(d, "_SoapySDR*")):
                _prepare_windows(d)
                break
    try:
        import SoapySDR
        _quiet_soapy(SoapySDR)
        return SoapySDR, ("found. " + PRELOAD_NOTE).strip()
    except ImportError:
        pass
    except Exception as e:                      # installed but broken (wrong Python version etc.)
        first = str(e)
    for d in _candidate_dirs():
        has = glob.glob(os.path.join(d, "SoapySDR.py")) or glob.glob(os.path.join(d, "_SoapySDR*"))
        if not has:
            continue
        if d not in sys.path:
            sys.path.append(d)
        if IS_WIN:
            _prepare_windows(d)
        try:
            import SoapySDR
            return SoapySDR, f"found in {d}. {PRELOAD_NOTE}".strip()
        except Exception as e:
            first = f"{e} (looked in {d})"
            m = re.search(r"python(\d)\.?(\d+)", d.replace("\\", "/"), re.I)
            if m and (int(m.group(1)), int(m.group(2))) != sys.version_info[:2]:
                first += (f" The radio library there is made for Python {m.group(1)}.{m.group(2)}, "
                          f"but this program runs on Python {sys.version_info[0]}.{sys.version_info[1]}.")
    return None, ("SoapySDR is not installed or does not match this Python. " + first).strip()

# ---------------------------------------------------------------------------
# "Why is my radio not found?"  Asks Windows what is on USB and which driver each device uses,
# then says in plain words what to do. Only runs when a radio was NOT found.
# ---------------------------------------------------------------------------
USB_IDS = {"rtl": ("0BDA", ("2838", "2832")), "sdrplay": ("1DF7", None)}
GOOD_DRIVERS = ("winusb", "libusb", "libusbk", "usbccgp")


def usb_rows_windows():
    """[(instance id, status, driver service)] for present USB devices; [] if it cannot be asked."""
    import subprocess
    ps = ("Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match '^USB.VID_(0BDA|1DF7)' } | "
          "ForEach-Object { $s = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName DEVPKEY_Device_Service "
          "-ErrorAction SilentlyContinue).Data; '{0}|{1}|{2}' -f $_.InstanceId, $_.Status, $s }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                           capture_output=True, text=True, timeout=25)
    except Exception:
        return []
    rows = []
    for ln in (r.stdout or "").splitlines():
        p = ln.strip().split("|")
        if len(p) >= 3 and p[0]:
            rows.append((p[0], p[1], p[2]))
    return rows


def explain_missing_radio(kind, rows, sdrplay_service=None):
    """Plain sentence(s) for why a radio of kind 'rtl' or 'sdrplay' was not found. Pure: rows come from usb_rows_windows()
    (or a test). sdrplay_service: True/False/None (running / not running / unknown)."""
    vid, pids = USB_IDS[kind]
    mine = []
    for iid, status, svc in rows:
        m = re.match(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", iid.upper())
        if m and m.group(1) == vid and (pids is None or m.group(2) in pids):
            mine.append((iid, status, (svc or "").strip()))
    if kind == "rtl":
        if not mine:
            return ("Windows does not see an RTL-SDR dongle on USB at all. Plug it in directly (not through a weak hub), "
                    "try another USB port or cable, and close any other radio program.")
        bad = [x for x in mine if x[2].lower() not in GOOD_DRIVERS]
        if bad:
            return ("Windows sees the dongle but it uses the wrong driver (%s). Run Zadig (zadig.akeo.ie), choose Options > List All Devices, "
                    "pick 'Bulk-In, Interface (Interface 0)' (USB ID 0BDA 2838) and Replace Driver with WinUSB. Then unplug and replug the dongle."
                    % (bad[0][2] or "none"))
        return ("Windows sees the dongle and its driver is right, so another program is probably using it (SDR#, SDR++, rtl_tcp), "
                "or the radio library has no RTL-SDR part. Close other radio programs, unplug and replug the dongle, and scan again.")
    if not mine:
        return ("Windows does not see an SDRplay on USB. Plug it in directly, try another port or cable, and make sure the "
                "SDRplay API is installed (sdrplay.com).")
    if sdrplay_service is False:
        return "The SDRplay is plugged in, but the 'SDRplay API Service' is not running. Restart the computer, or start that service in Windows Services."
    return ("Windows sees the SDRplay. Another program may be using it (SDR Uno, SDRconsole, SDR++), or the SDRplay API needs a computer restart "
            "after installing. Close other radio programs and scan again.")


def why_radio_missing(kind):
    """Windows only (empty text elsewhere or if it cannot be asked)."""
    if not IS_WIN:
        return ""
    try:
        rows = usb_rows_windows()
        svc = None
        if kind == "sdrplay":
            import subprocess
            r = subprocess.run(["sc", "query", "SDRplayAPIService"], capture_output=True, text=True, timeout=10)
            svc = ("RUNNING" in (r.stdout or "")) if r.returncode == 0 else False
        return explain_missing_radio(kind, rows, svc)
    except Exception:
        return ""


RTL_IDS = ("rtl1", "rtl2", "rtl3", "rtl4")      # the places an RTL-SDR dongle can take in a slot's Radio chooser


# ---------------------------------------------------------------------------
# S-units. The program always CALCULATES in dB (more resolution); S-units are only a
# friendlier way to SHOW the same number. Standard amateur scale: 6 dB per S-unit,
# S9 = -73 dBm up to 30 MHz and -93 dBm above 30 MHz, S1 = 48 dB below S9.
# They mean something only when the slot's Calibration makes the level a true dBm.
# (The same rule is written in JavaScript in panel.html and make_map.py - keep them alike.)
# ---------------------------------------------------------------------------
def s9_dbm(mhz):
    return -73.0 if float(mhz or 0) < 30.0 else -93.0


def s_unit_value(db, mhz):
    """Decimal S-units: S9 = 9.0, S5 = 5.0; above S9 it keeps counting in dB over S9 (returns (s, over_db))."""
    over = float(db) - s9_dbm(mhz)
    if over >= 0:
        return 9.0, over
    return max(0.0, 9.0 + over / 6.0), 0.0


def s_unit_text(db, mhz):
    """'S7', 'S9', 'S9+12' or 'S0' (below S1)."""
    if db is None:
        return ""
    s, over = s_unit_value(db, mhz)
    if over >= 1.0:
        return "S9+%d" % round(over)
    if s < 0.5:
        return "S0"
    return "S%d" % round(s)


def host_only(h):
    """The host part of a Host header, lower case, without the port ("[::1]:8790" -> "[::1]")."""
    h = (h or "").strip().lower()
    if h.startswith("["):
        return h[:h.find("]") + 1] if "]" in h else h
    return h.split(":")[0]


# ----------------------------------------------------------------------------
# Sound tuning (2.0.0a): the AGC-off volume, the AGC strength and the AGC recovery speed. One small file in the Settings
# folder, read by the control panel and by the logger (two programs), so a change reaches both at once.
# ----------------------------------------------------------------------------
AUDIO_TUNE_DEFAULT = {"agc_off_db": 66.0, "agc_strength_db": 0.0, "agc_recovery": 1.0}
# agc_off_db: volume when AGC is Off (66 dB is the old fixed value). agc_strength_db: the most one loud burst may turn the
# volume down (0 = the built-in value for each speed). agc_recovery: 1 = as before, 2 = twice as fast, 0.5 = half as fast.
_AT = {"t": 0.0, "mt": -1.0, "v": dict(AUDIO_TUNE_DEFAULT)}


def _audio_tune_path():
    return os.path.join(sub_dir("Settings"), "audio_tune.json")


def audio_tune_clean(d):
    out = dict(AUDIO_TUNE_DEFAULT)
    try:
        out["agc_off_db"] = max(40.0, min(90.0, float(d.get("agc_off_db", out["agc_off_db"]))))
        out["agc_strength_db"] = max(0.0, min(12.0, float(d.get("agc_strength_db", out["agc_strength_db"]))))
        out["agc_recovery"] = max(0.25, min(4.0, float(d.get("agc_recovery", out["agc_recovery"]))))
    except Exception:
        return dict(AUDIO_TUNE_DEFAULT)
    return out


def audio_tune():
    """The current sound tuning. Looks at the file at most once a second."""
    import time as _t
    now = _t.time()
    if now - _AT["t"] < 1.0:
        return _AT["v"]
    _AT["t"] = now
    try:
        p = _audio_tune_path()
        mt = os.path.getmtime(p)
        if mt != _AT["mt"]:
            import json
            with open(p, encoding="utf-8") as f:
                _AT["v"] = audio_tune_clean(json.load(f))
            _AT["mt"] = mt
    except FileNotFoundError:
        _AT["v"] = dict(AUDIO_TUNE_DEFAULT)
    except Exception:
        pass                                   # a damaged file: keep what we had
    return _AT["v"]


def audio_tune_save(d):
    import json
    v = audio_tune_clean(d)
    os.makedirs(sub_dir("Settings"), exist_ok=True)
    with open(_audio_tune_path(), "w", encoding="utf-8") as f:
        json.dump(v, f)
    _AT["v"] = v
    _AT["t"] = 0.0
    _AT["mt"] = -1.0
    return v


def soapy_driver_state(module_word, pretty):
    """Is the driver for one SoapySDR radio (module_word = 'sdrplay' or 'rtlsdr') installed? No radio is opened.
    Returns ("ok" | "missing", plain sentence)."""
    try:
        soapy, note = find_soapy()
    except Exception as e:
        return "missing", "The radio library (SoapySDR) could not be loaded: %s" % e
    if soapy is None:
        return "missing", ("The radio library (SoapySDR) is not installed, or Python cannot find it, so %s cannot be used. "
                           "Run the installer again." % pretty)
    try:
        mods = [str(m).lower() for m in soapy.listModules()]
    except Exception:
        return "ok", ""
    if mods and not any(module_word in m for m in mods):
        return "missing", ("SoapySDR is installed, but its %s driver is missing. Run the installer again (or, for the SDRplay, install "
                           "the SDRplay API from sdrplay.com first)." % pretty)
    return "ok", ""

_RTL_DEVICES = {}


_RTL_POS = {}                  # key of an open dongle -> its true position among all the dongles (set by the caller)


def _pid_running(pid):
    """Is this process number a running program? (no console window, no tasklist)"""
    try:
        pid = int(pid)
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x1000, False, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            k.CloseHandle(h)
            return bool(ok) and code.value == 259             # STILL_ACTIVE
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


def _held_files():
    try:
        import nt_log
        return glob.glob(os.path.join(nt_log.log_dir(), "rtl_held_*.json"))
    except Exception:
        return []


def _write_held(key, pos):
    """3.0.0l: with a radio helper per dongle, the dongle one program holds open is invisible to the others (the driver no longer lists a dongle
    that is open). Each holder writes a small note naming the dongle it holds so the others can add it back to their list."""
    try:
        import json
        import nt_log
        d = dict(key)
        path = os.path.join(nt_log.log_dir(), "rtl_held_%d_%s.json" % (os.getpid(), "x" if pos is None else pos))
        with open(path, "w") as f:
            json.dump({"pid": os.getpid(), "serial": d.get("serial", ""), "pos": pos}, f)
    except Exception:
        pass


def rtl_device(SoapySDR, args, pos=None):
    """Open an RTL-SDR dongle ONCE and keep it open for the life of the program (2.0.0u).
    On Windows the dongle driver crashes the whole program ("access violation") when its device handle is let go, which happened every time a
    live view was stopped or restarted (for example when a slot's radio was changed). So the handle is never let go: every later
    live view or logger run reuses it. The dongle stays held until RFI Trail is closed (close it before using the dongle in another program).
    pos: the dongle's true position among all the dongles (see rtl_list); it is written down so other programs know this one is taken."""
    key = tuple(sorted((str(k), str(v)) for k, v in dict(args).items()))
    d = _RTL_DEVICES.get(key)
    if d is None:
        d = SoapySDR.Device(dict(args))
        _RTL_DEVICES[key] = d
    if pos is not None:
        _RTL_POS[key] = pos
    _write_held(key, _RTL_POS.get(key))
    return d


def rtl_held():
    """The dongles held open: by this program (see rtl_device) and by the radio helpers of this program (they write a note each). A dongle that
    is open no longer shows up when Windows is asked which dongles are there, so the list of dongles must add these back.
    Returns dicts: serial, label, pos (pos is None when it is not known)."""
    out = []
    for key in _RTL_DEVICES:
        d = dict(key)
        pos = _RTL_POS.get(key)
        if pos is None and d.get("rtl") not in (None, ""):
            pos = int(d.get("rtl") or 0)
        out.append({"serial": d.get("serial", ""), "label": "RTL-SDR (held open by RFI Trail)", "pos": pos, "mine": True})
    import json
    for p in _held_files():
        try:
            j = json.load(open(p))
        except Exception:
            continue
        if int(j.get("pid", -1)) == os.getpid():
            continue                                           # this program's own (listed above)
        if not _pid_running(j.get("pid", -1)):
            try:
                os.remove(p)                                   # its program is gone: the dongle is free again
            except Exception:
                pass
            continue
        out.append({"serial": j.get("serial", ""), "label": "RTL-SDR (held open by RFI Trail)", "pos": j.get("pos"), "mine": False})
    return out


_RTL_STATE = {}


def rtl_state(dev):
    """What a dongle was last set to (rate, direct sampling, frequency), kept with its handle, so a live view that starts again does not
    set again what is already set (setting the sample rate of a dongle that was opened before crashed the program on Windows)."""
    return _RTL_STATE.setdefault(id(dev), {})
