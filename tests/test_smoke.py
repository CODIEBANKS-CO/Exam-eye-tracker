"""Regression smoke test of the exam flow through ExamApp.handle (no HTTP, no camera).
Run from the project folder:  python <this file>   (usage: smoke_test.py [questions.json])
It must give the same results before and after the exam-record change."""
import csv, json, os, sys, tempfile

PROJECT = os.getcwd()
sys.path.insert(0, PROJECT)
from facelib import config as cfg
from examapp.monitor import NullMonitor
from examapp.server import ExamApp

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, extra)


tmp = tempfile.mkdtemp()
cfg.EXAM_RESULTS_DIR = os.path.join(tmp, "results")
if hasattr(cfg, "EXAM_DB_FILE"):
    cfg.EXAM_DB_FILE = os.path.join(tmp, "exams.db")
qfile = sys.argv[1] if len(sys.argv) > 1 else os.path.join(PROJECT, "questions.json")
KEY = {q["id"]: q["answer"] for q in json.load(open(qfile))["questions"]}
TEXT = {q["id"]: q["options"] for q in json.load(open(qfile))["questions"]}

app = ExamApp(NullMonitor(), qfile)
st, info = app.handle("GET", "/api/info", {})
check("info ok", st == 200 and info["questions"] == len(KEY) and info["minutes"] == cfg.EXAM_MINUTES, info)
check("info has title", bool(info["title"]))

st, _ = app.handle("POST", "/api/start", {"name": "", "candidate_id": "x", "consent": True})
check("start needs a name", st == 400)
st, _ = app.handle("POST", "/api/start", {"name": "Ada", "candidate_id": "c1", "consent": False})
check("start needs consent", st == 400)
st, r = app.handle("POST", "/api/start", {"name": "Ada Lovelace", "candidate_id": "c1", "consent": True})
check("start ok", st == 200 and r.get("token"), r)
tok = r["token"]
st, _ = app.handle("POST", "/api/start", {"name": "Bob", "candidate_id": "c2", "consent": True})
check("second start refused while one is running", st == 409)

st, p = app.handle("POST", "/api/exam", {"token": tok})
check("payload questions", st == 200 and len(p["questions"]) == len(KEY))
check("payload has no answer key", '"answer"' not in json.dumps(p) and "correct" not in json.dumps(p))
st, _ = app.handle("POST", "/api/answer", {"token": tok, "qid": "q1", "choice": 0})
check("answer before begin refused", st == 409)
st, _ = app.handle("POST", "/api/begin", {"token": tok})
check("begin ok", st == 200)

right = 0
for q in p["questions"]:
    want = KEY[q["id"]]
    shown = q["options"].index(TEXT[q["id"]][want])
    pick = shown if right < len(KEY) - 3 else (shown + 1) % len(q["options"])
    st, _ = app.handle("POST", "/api/answer", {"token": tok, "qid": q["id"], "choice": pick})
    assert st == 200
    right += 1
expected = len(KEY) - 3
st, f = app.handle("POST", "/api/submit", {"token": tok})
check("submit ok", st == 200 and f["finished"] and f["answered"] == len(KEY), f)
check("score right", f.get("score") == expected, f)
st, _ = app.handle("POST", "/api/answer", {"token": tok, "qid": "q1", "choice": 0})
check("answer after finish refused", st == 409)

files = [x for x in os.listdir(cfg.EXAM_RESULTS_DIR) if x.endswith(".json")]
check("result file written", len(files) == 1, files)
res = json.load(open(os.path.join(cfg.EXAM_RESULTS_DIR, files[0])))
check("result score", res["score"] == expected and res["out_of"] == len(KEY))
check("result candidate", res["candidate"] == "Ada Lovelace" and res["candidate_id"] == "c1")
with open(os.path.join(cfg.EXAM_RESULTS_DIR, "summary.csv"), newline="") as fh:
    rows = list(csv.DictReader(fh))
check("summary row", len(rows) == 1 and rows[0]["score"] == str(expected), rows)

st, a = app.handle("POST", "/api/admin/login", {"key": "wrong"})
check("wrong admin key refused", st in (401, 403, 429), (st, a))
st, a = app.handle("POST", "/api/admin/login", {"key": app.auth.key})
check("admin login", st == 200 and a.get("token"))
live = app.admin_live(a["token"])
check("admin live shows candidate", live["session"]["candidate"] == "Ada Lovelace" and live["title"] == info["title"])
hist = app.admin_history(a["token"])
check("admin history", hist and hist[0]["candidate"] == "Ada Lovelace" if isinstance(hist, list) else bool(hist), hist)

# time up
class Clock:
    t = 1000.0
    def __call__(self):
        return self.t
clock = Clock()
app2 = ExamApp(NullMonitor(), qfile, clock=clock)
st, r = app2.handle("POST", "/api/start", {"name": "Late", "candidate_id": "c9", "consent": True})
t2 = r["token"]
app2.handle("POST", "/api/begin", {"token": t2})
clock.t += cfg.EXAM_MINUTES * 60 + cfg.EXAM_SUBMIT_GRACE_SECONDS + 1
st, f = app2.handle("POST", "/api/state", {"token": t2})
check("time up finishes the exam", f.get("finished") is True and f.get("reason") == "time up", f)

print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
