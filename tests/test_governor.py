import os, sys
sys.path.insert(0, os.getcwd())
from facelib import config as cfg
from examapp.multi import MultiHost
passed = failed = 0
def check(n, c, x=""):
    global passed, failed
    if c: passed += 1; print("PASS", n)
    else: failed += 1; print("FAIL", n, x)
import tempfile
from examapp.store import ExamStore
st = ExamStore(os.path.join(tempfile.mkdtemp(), "g.db")); e = st.create_exam("G", 10, [{"text": "q", "options": ["a", "b"], "answer": 0}], {}); st.publish(e.id); e = st.start(e.id)
h = MultiHost(e, st)
check("starts at full rate", h.load_scale == 1.0 and h._fps_for(4.0) == 4.0 and h._fps_for(10.0) == 10.0)
h.load_scale = h._govern(100, 30, 20); check("drops 30% -> slower", abs(h.load_scale - 0.8) < 1e-9 and h._fps_for(4.0) == 3.2)
h.load_scale = h._govern(100, 0, 400); check("slow answers -> slower", abs(h.load_scale - 0.64) < 1e-9)
for _ in range(20): h.load_scale = h._govern(100, 90, 10)
check("never below the floor", h.load_scale == 0.25 and h._fps_for(4.0) == 1.0 and h._fps_for(10.0) == 4.0, (h.load_scale, h._fps_for(10.0)))
h2 = MultiHost(e, st)
h2.load_scale = h2._govern(100, 0, 400)        # the first fall from full rate keeps the short wait of 3 clear checks
check("first fall keeps hold 3", h2._hold == 3 and abs(h2.load_scale - 0.8) < 1e-9, h2._hold)
for i in range(2): h2.load_scale = h2._govern(100, 0, 10)
check("no rise before the hold is over", abs(h2.load_scale - 0.8) < 1e-9, h2.load_scale)
h2.load_scale = h2._govern(100, 0, 10); check("rises 15% after the hold", abs(h2.load_scale - 0.92) < 1e-9, h2.load_scale)
h2.load_scale = h2._govern(100, 40, 10); check("falls again, hold doubles to 6", h2._hold == 6 and abs(h2.load_scale - 0.736) < 1e-9, (h2._hold, h2.load_scale))
for i in range(40): h2.load_scale = h2._govern(100, 90, 10)
check("hold capped at 30", h2._hold == 30)
h3 = MultiHost(e, st); h3.load_scale = 0.99
for i in range(3): h3.load_scale = h3._govern(100, 0, 10)
check("never above 1.0", h3.load_scale == 1.0)
check("too few pictures to judge by drops", (h3._govern(3, 3, 0), h3._clear_checks)[1] == 1)
check("info and counts carry the rate", h3.info()["frame_fps"] == 4.0 and h3.counts()["picture_rate"] == 4.0 and h2.counts()["picture_rate"] == 1.0, (h3.info()["frame_fps"], h2.counts()))
h.stop(); h2.stop(); h3.stop(); print(f"\n{passed} pass, {failed} fail"); sys.exit(1 if failed else 0)
