"""3.0.0q: when a GPS app only sends a position every N seconds, the program says so (and how to fix it) instead of 'stopped updating'."""
import os, sys, time, socket, threading
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import nt_logger as RL
from test_gps_without_rmc import sent                       # (also runs that file's checks: fine, they are quick)

SET = [sent("GPRMC,160214.928,A,3413.984,N,08400.686,W,0.0,0.0,021226,,,A"),
       sent("GPGGA,160214.928,3413.984,N,08400.686,W,1,09,0.9,300.0,M,-30.0,M,,"),
       sent("GPGLL,3413.984,N,08400.686,W,160214.928,A")]

def run(gap, secs):
    stop = threading.Event()
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    def serve():
        c, _ = srv.accept()
        while not stop.is_set():
            for l in SET: c.sendall(l.encode())            # a whole set at once, like the phone app does
            time.sleep(gap)
        c.close(); srv.close()
    threading.Thread(target=serve, daemon=True).start()
    g = RL.NmeaGps("tcp:127.0.0.1:%d" % srv.getsockname()[1]); g.start()
    time.sleep(secs); iv = g.update_interval(); n = len(g.upd); g.stop(); stop.set()
    return iv, n

iv, n = run(1.5, 8.0)
assert iv is not None and 1.2 < iv < 1.9 and n >= 4, (iv, n)        # three sentences per set count ONCE
m = RL.gps_stale_message(6, iv)
assert "stopped updating" in m and "Location Services" in m, m       # a normal gap: the usual advice
m = RL.gps_stale_message(9, 15.2)
assert "every 15 seconds" in m and "1 second" in m and "9 s ago" in m, m
assert "Location Services" not in m
assert RL.gps_stale_message(7, None).startswith("Connected to the GPS app, but its position stopped")
iv, n = run(1.0, 1.2); assert iv is None, iv                          # fewer than three updates: no claim yet
print("PASS the program names a slow GPS app (every N seconds, set it to 1 second); sets count once; normal gaps keep the usual advice")
