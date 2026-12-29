"""Exam from a record: rules applied, launcher choices, and a real run of the launcher over HTTP.
Run from the project folder."""
import json, os, shutil, signal, socket, subprocess, sys, tempfile, time, urllib.request, urllib.error

PROJECT = os.getcwd()
sys.path.insert(0, PROJECT)
from facelib import config as cfg
import exam_app
from examapp.monitor import NullMonitor
from examapp.server import ExamApp
from examapp.store import ExamStore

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
Q = [{"id": f"q{i}", "text": f"Question {i}?", "options": ["right", "wrong", "other"], "answer": 0} for i in range(1, 9)]
store = ExamStore(os.path.join(tmp, "e.db"))


def make(title="Rules", minutes=15, rules=None, status="running"):
    e = store.create_exam(title, minutes, Q, rules)
    if status != "draft":
        store.publish(e.id)
    if status == "running":
        e = store.start(e.id)
    return store.get(e.id)


def sit(app, name="Ada", cid="c1"):
    st, r = app.handle("POST", "/api/start", {"name": name, "candidate_id": cid, "consent": True})
    assert st == 200, r
    tok = r["token"]
    app.handle("POST", "/api/begin", {"token": tok})
    st, p = app.handle("POST", "/api/exam", {"token": tok})
    return tok, p


# ---- rules from the record are used
exam = make("Rules A", 15, {"shuffle_questions": False, "shuffle_options": False, "show_score": False})
app = ExamApp(NullMonitor(), exam=exam)
app.store = store
st, info = app.handle("GET", "/api/info", {})
check("info: title, id, minutes come from the record", info["title"] == "Rules A" and info["exam_id"] == exam.id and info["minutes"] == 15)
check("info: show_score rule", info["show_score"] is False)
tok, p = sit(app)
check("rule shuffle off: file order", [q["id"] for q in p["questions"]] == [q["id"] for q in Q])
check("rule shuffle off: options in file order", all(q["options"] == ["right", "wrong", "other"] for q in p["questions"]))
check("payload minutes from the record", p["minutes"] == 15)
for q in p["questions"]:
    app.handle("POST", "/api/answer", {"token": tok, "qid": q["id"], "choice": 0})
st, f = app.handle("POST", "/api/submit", {"token": tok})
check("show_score false hides the score", f["finished"] and "score" not in f and f["show_score"] is False, f)
files = [x for x in os.listdir(cfg.EXAM_RESULTS_DIR) if x.endswith(".json")]
res = json.load(open(os.path.join(cfg.EXAM_RESULTS_DIR, files[0])))
check("result still has the score for the invigilator", res["score"] == len(Q))
check("result names the exam", res["exam_id"] == exam.id and res["exam_title"] == "Rules A")
actions = [r["action"] for r in store.audit(exam.id)]
check("audit: sitting registered, started, finished", {"sitting_registered", "sitting_started", "sitting_finished"} <= set(actions), actions)
check("audit: sitting lines say who", any("c1" in r["detail"] for r in store.audit(exam.id) if r["action"] == "sitting_started"))
check("audit chain intact after sittings", store.verify_audit()[0])

exam2 = make("Rules B", 10, {"show_score": True, "shuffle_questions": True})
app2 = ExamApp(NullMonitor(), exam=exam2)
orders = set()
for n in range(6):
    app2.session = None
    tok2, p2 = sit(app2, "N", f"id{n}")
    orders.add(tuple(q["id"] for q in p2["questions"]))
    app2.handle("POST", "/api/submit", {"token": tok2})
check("rule shuffle on: orders differ between candidates", len(orders) > 1, len(orders))
st, f2 = app2.handle("POST", "/api/state", {"token": tok2})
check("show_score true shows it", f2.get("show_score") is True and "score" in f2, f2)

# a camera-ish monitor to check the gaze and face rules
class FakeMon(NullMonitor):
    def __init__(self):
        super().__init__()
        self.status = {**self.status, "state": "running"}
check("gaze rule false overrides the program setting", ExamApp(FakeMon(), exam=make("G0", 5, {"gaze": False})).gaze_wanted() is False)
cfg_gaze = cfg.EXAM_GAZE
cfg.EXAM_GAZE = False
check("gaze rule true overrides the program setting", ExamApp(FakeMon(), exam=make("G1", 5, {"gaze": True})).gaze_wanted() is True)
check("open gaze rule follows the program (False)", ExamApp(FakeMon(), exam=make("G2", 5)).gaze_wanted() is False)
cfg.EXAM_GAZE = True
check("open gaze rule follows the program (True)", ExamApp(FakeMon(), exam=make("G3", 5)).gaze_wanted() is True)
cfg.EXAM_GAZE = cfg_gaze
fr = ExamApp(NullMonitor(), exam=make("F", 5, {"face_required": True}))
check("face_required rule in info", fr.handle("GET", "/api/info", {})[1]["face_required"] is True)

# minutes override for one run
ov = ExamApp(NullMonitor(), exam=make("Ov", 15), minutes=3)
check("minutes override beats the record", ov.minutes == 3 and ov.handle("GET", "/api/info", {})[1]["minutes"] == 3)
t3, p3 = sit(ov)
check("override reaches the session", p3["minutes"] == 3)
check("record itself unchanged by the override", store.get(exam.id).minutes == 15)

# live view for the invigilator
tokA = ov.handle("POST", "/api/admin/login", {"key": ov.auth.key})[1]["token"]
live = ov.admin_live(tokA)
check("admin live carries exam id and minutes", live["exam_id"] == ov.exam_id and live["minutes"] == 3 and live["elapsed"] >= 0)

# ---- launcher choices (no server started)
db = os.path.join(tmp, "launch.db")
qfile = os.path.join(tmp, "q.json")
json.dump({"title": "Launch me", "questions": Q}, open(qfile, "w"))
args = exam_app.parse_args(["--db", db, "--questions", qfile, "--no-camera"])
st1, ex1 = exam_app.choose_exam(args)
check("launcher: imports and opens the file's exam", ex1.status == "running" and ex1.title == "Launch me", ex1.status)
st1.disconnect()
st2, ex2 = exam_app.choose_exam(args)
check("launcher: second launch reuses the same exam", ex2.id == ex1.id and len(st2.list_exams()) == 1)
a2 = [r["action"] for r in st2.audit(ex1.id)]
check("launcher: audit shows create, publish, start once", a2.count("create") == 1 and a2.count("publish") == 1 and a2.count("start") == 1, a2)
json.dump({"title": "Launch me", "questions": Q[:5]}, open(qfile, "w"))
st2.disconnect()
st3, ex3 = exam_app.choose_exam(args)
check("launcher: a changed file is a new exam", ex3.id != ex1.id and len(st3.questions if hasattr(st3, "questions") else ex3.questions) == 5)
st3.close(ex3.id)
st3.disconnect()
try:
    exam_app.choose_exam(args)
    check("launcher: closed exam refused", False)
except exam_app.ExamChoiceError as e:
    check("launcher: closed exam refused with the way out", "closed" in str(e) and "Reopen" in str(e), str(e))
a_by_id = exam_app.parse_args(["--db", db, "--exam", ex1.id.lower()])
check("launcher: --exam by id (any case)", exam_app.choose_exam(a_by_id)[1].id == ex1.id)
try:
    exam_app.choose_exam(exam_app.parse_args(["--db", db, "--exam", "EX-NOPE22"]))
    check("launcher: unknown exam id refused", False)
except exam_app.ExamChoiceError as e:
    check("launcher: unknown exam id refused and lists the known ones", "no exam" in str(e) and ex1.id in str(e), str(e))
dstore = ExamStore(db)
dr = dstore.create_exam("Still a draft", 5, Q)
try:
    exam_app.choose_exam(exam_app.parse_args(["--db", db, "--exam", dr.id]))
    check("launcher: draft refused", False)
except exam_app.ExamChoiceError as e:
    check("launcher: draft refused: says publish", "Publish" in str(e), str(e))
dstore.publish(dr.id)
check("launcher: published exam is opened by --exam", exam_app.choose_exam(exam_app.parse_args(["--db", db, "--exam", dr.id]))[1].status == "running")
bad = os.path.join(tmp, "bad.json")
open(bad, "w").write(json.dumps({"questions": [{"id": "x", "text": "t", "options": ["a"], "answer": 0}]}))
try:
    exam_app.choose_exam(exam_app.parse_args(["--db", db, "--questions", bad]))
    check("launcher: bad question file refused", False)
except exam_app.ExamChoiceError as e:
    check("launcher: bad question file refused with the reason", "options" in str(e), str(e))
try:
    exam_app.choose_exam(exam_app.parse_args(["--db", db, "--questions", os.path.join(tmp, "missing.json")]))
    check("launcher: missing question file refused", False)
except exam_app.ExamChoiceError as e:
    check("launcher: missing question file refused", "Cannot open" in str(e), str(e))
nb = exam_app.parse_args(["--db", db, "--exam", dr.id, "--no-camera", "--no-gaze"])
app_ng, _ = exam_app.build(nb)
check("--no-gaze wins over the exam's rule, this run only", app_ng.gaze_wanted() is False and dstore.get(dr.id).rules.get("gaze") is None
      and app_ng.rule("gaze") is False)
cfg.EXAM_GAZE = True


# ---- a real run of the launcher, as the user would do it
def free_port():
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


work = os.path.join(tmp, "project")
shutil.copytree(PROJECT, work, ignore=shutil.ignore_patterns("__pycache__", "models", "results", "exams.db", "events.csv", "snapshots"))
port = free_port()
proc = subprocess.Popen([sys.executable, "exam_app.py", "--no-camera", "--no-browser", "--port", str(port)], cwd=work,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def call(path, body=None, method=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method=method or ("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


up = False
for _ in range(60):
    try:
        up = call("/api/info")[0] == 200
        break
    except OSError:
        time.sleep(0.25)
check("real launcher: server came up", up)
if up:
    st, info = call("/api/info")
    check("real launcher: info", info["questions"] == 15 and info["exam_id"].startswith("EX-") and info["minutes"] == cfg.EXAM_MINUTES, info)
    st, r = call("/api/start", {"name": "Web Tester", "candidate_id": "w1", "consent": True})
    tk = r["token"]
    call("/api/begin", {"token": tk})
    st, p = call("/api/exam", {"token": tk})
    check("real launcher: no answer key over HTTP", '"answer"' not in json.dumps(p) and len(p["questions"]) == 15)
    call("/api/answer", {"token": tk, "qid": p["questions"][0]["id"], "choice": 0})
    st, f = call("/api/submit", {"token": tk})
    check("real launcher: submitted", st == 200 and f["finished"], f)
    st, page = call("/api/exam", {"token": "nope"})
    check("real launcher: wrong token refused", st == 401)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as rr:
        check("real launcher: exam page served", rr.status == 200 and b"<html" in rr.read(2000).lower())
proc.send_signal(signal.SIGINT)
try:
    out, _ = proc.communicate(timeout=10)
except subprocess.TimeoutExpired:
    proc.kill()
    out, _ = proc.communicate()
check("real launcher: prints the exam id and stops cleanly", "Exam ready:" in out and "(EX-" in out and proc.returncode == 0, out[-500:])
real = ExamStore(os.path.join(work, "exams.db"))
rows = real.list_exams()
check("real launcher: exams.db holds one running exam", len(rows) == 1 and rows[0]["status"] == "running", rows)
acts = [r["action"] for r in real.audit(rows[0]["id"])] if rows else []
check("real launcher: audit has the whole story", acts.count("sitting_finished") == 1 and "start" in acts and "create" in acts, acts)
resf = [x for x in os.listdir(os.path.join(work, "results")) if x.endswith(".json")] if os.path.isdir(os.path.join(work, "results")) else []
check("real launcher: result file names the exam", resf and json.load(open(os.path.join(work, "results", resf[0])))["exam_id"] == rows[0]["id"])
# second launch of the same program in the same folder reuses the exam
proc = subprocess.Popen([sys.executable, "exam_app.py", "--no-camera", "--no-browser", "--port", str(free_port())], cwd=work,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(2.5)
proc.send_signal(signal.SIGINT)
out2, _ = proc.communicate(timeout=10)
check("relaunch: no second import", "Imported" not in out2 and len(real.list_exams()) == 1, out2[-300:])
real.close(rows[0]["id"])
proc = subprocess.Popen([sys.executable, "exam_app.py", "--no-camera", "--no-browser", "--port", str(free_port())], cwd=work,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
out3, _ = proc.communicate(timeout=15)
check("relaunch of a closed exam: clear message, exit code 1", proc.returncode == 1 and "Cannot open the exam" in out3 and "Reopen" in out3, out3[-300:])

print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
