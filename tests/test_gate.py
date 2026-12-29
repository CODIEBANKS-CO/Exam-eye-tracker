import os, sys, threading, time
sys.path.insert(0, os.getcwd())
from facelib import config as cfg, gate
passed = failed = 0
def check(n, c, x=""):
    global passed, failed
    if c: passed += 1; print("PASS", n)
    else: failed += 1; print("FAIL", n, x)
def peak(threads=12):
    now = [0]; top = [0]; lock = threading.Lock()
    def work():
        with gate.inference():
            with lock: now[0] += 1; top[0] = max(top[0], now[0])
            time.sleep(0.05)
            with lock: now[0] -= 1
    ts = [threading.Thread(target=work) for _ in range(threads)]
    [t.start() for t in ts]; [t.join() for t in ts]; return top[0]
cfg.ANALYSIS_WORKERS = 3; check("limit 3 holds", peak() == 3 and gate.limit() == 3)
cfg.ANALYSIS_WORKERS = 1; check("limit 1 holds", peak() == 1)
cfg.ANALYSIS_WORKERS = -1; check("no limit", peak() == 12 and gate.limit() == 0)
cfg.ANALYSIS_WORKERS = 0; check("automatic is half the cores, at least 2", gate.limit() == max(2, (os.cpu_count() or 2) // 2), gate.limit())
cfg.ANALYSIS_WORKERS = 2
try:
    with gate.inference(): raise ValueError("model failed")
except ValueError: pass
check("a failing run gives its place back", peak(4) == 2)
print(f"\n{passed} pass, {failed} fail"); sys.exit(1 if failed else 0)
