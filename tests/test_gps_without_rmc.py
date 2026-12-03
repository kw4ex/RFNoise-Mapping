"""3.0.0p: a GPS app that mixes its sentences (GPS Metrics) keeps the position fresh even when RMC is rare or missing."""
import os, sys, time, socket, threading
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import nt_logger as RL

def sent(body):
    c = 0
    for ch in body: c ^= ord(ch)
    return "$%s*%02X\r\n" % (body, c)

def serve(lines_fn, stop):
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    def run():
        c, _ = srv.accept()
        i = 0
        while not stop.is_set():
            for l in lines_fn(i):
                try: c.sendall(l.encode())
                except OSError: return
            i += 1; time.sleep(0.2)
        c.close(); srv.close()
    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]

def run_case(lines_fn, secs=2.5):
    stop = threading.Event(); port = serve(lines_fn, stop)
    g = RL.NmeaGps("tcp:127.0.0.1:%d" % port); g.start()
    times = []; t0 = time.time()
    while time.time() - t0 < secs:
        f = g.latest()
        if f is not None and (not times or f.t_rx != times[-1]): times.append(f.t_rx)
        time.sleep(0.05)
    f = g.latest(); g.stop(); stop.set()
    return g, f, times

GLL = "GPGLL,3413.984,N,08400.686,W,160214.928,A"
GGA = "GPGGA,160214.928,3413.984,N,08400.686,W,1,09,0.9,300.0,M,-30.0,M,,"
VTG = "GPVTG,313.5,T,,M,5.00,N,9.26,K"
# 1. only GLL + VTG: no RMC at all. The position must still arrive and keep updating.
g, f, times = run_case(lambda i: [sent(VTG), sent(GLL)])
assert f is not None and abs(f.lat - 34.2331) < 0.001 and abs(f.lon + 84.0114) < 0.001, f
assert len(times) >= 5, ("the position must keep updating", len(times))
assert abs(f.speed_mps - 5.0 * RL.KNOTS_TO_MPS) < 0.01, f.speed_mps          # the speed comes from VTG
# 2. only GGA with a good fix quality
g, f, times = run_case(lambda i: [sent(GGA)])
assert f is not None and len(times) >= 5 and f.sats == 9, (f, len(times))
# 3. GLL that says "V" (no fix) and GGA quality 0 give NO position
g, f, times = run_case(lambda i: [sent("GPGLL,3413.984,N,08400.686,W,160214.928,V"), sent("GPGGA,160214.928,3413.984,N,08400.686,W,0,00,99.9,,M,,M,,")], 1.2)
assert f is None, f
# 4. the usual RMC still works
g, f, times = run_case(lambda i: [sent("GPRMC,160214.928,A,3413.984,N,08400.686,W,2.0,90.0,021226,,,A")], 1.5)
assert f is not None and abs(f.course_deg - 90.0) < 0.1 and len(times) >= 4, (f, len(times))
print("PASS position keeps updating from GLL/GGA/VTG without RMC; no-fix sentences give no position; RMC still works")
