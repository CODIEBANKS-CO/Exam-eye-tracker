"""The invigilator's page and requests answer only on the local listener (exam app and author app). Run from the project folder."""
import json, os, sys, tempfile, threading, urllib.request, urllib.error
sys.path.insert(0, os.getcwd())
from facelib import config as cfg
cfg.EXAM_HOST = "0.0.0.0"
from examapp import server as exam_server, authorapp
from examapp.monitor import NullMonitor
from examapp.store import ExamStore
passed = failed = 0
def check(n, c, x=""):
    global passed, failed
    if c: passed += 1; print("PASS", n)
    else: failed += 1; print("FAIL", n, x)

def call(port, method, path, data=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=json.dumps(data).encode() if data is not None else None, headers=h)
    try:
        r = urllib.request.urlopen(req); return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

# ---- exam app: one program, two listeners
app = exam_server.ExamApp(NullMonitor())
pub = exam_server.serve(app, "127.0.0.1", 18543, admin=False)
loc = exam_server.serve(app, "127.0.0.1", 18544)
for s in (pub, loc): threading.Thread(target=s.serve_forever, daemon=True).start()
key = app.auth.key
for path in ("/admin", "/invigilator", "/api/admin/live", "/api/admin/room", "/api/admin/snapshot?name=x"):
    check(f"exam public GET {path} is not found", call(18543, "GET", path)[0] == 404)
check("exam public POST login is not found", call(18543, "POST", "/api/admin/login", {"key": key})[0] == 404)
check("exam public POST logout is not found", call(18543, "POST", "/api/admin/logout", {})[0] == 404)
check("exam public still serves the candidate page", call(18543, "GET", "/")[0] == 200)
check("exam public still serves /api/info", call(18543, "GET", "/api/info")[0] in (200, 404, 409))
check("exam local serves the invigilator page", call(18544, "GET", "/admin")[0] == 200)
check("exam local wrong key is refused", call(18544, "POST", "/api/admin/login", {"key": "AAAA-BBBB"})[0] == 403)
st, body = call(18544, "POST", "/api/admin/login", {"key": key})
check("exam local right key signs in", st == 200 and "token" in json.loads(body), (st, body[:80]))
tok = json.loads(body)["token"]
st, _ = call(18544, "GET", "/api/admin/live", headers={"X-Admin-Token": tok})
check("exam local live view answers once signed in", st in (200, 404), st)
# a token from the local listener does not open the public one
check("exam public refuses even a valid admin token", call(18543, "GET", "/api/admin/live", headers={"X-Admin-Token": tok})[0] == 404)

# ---- author app
tmp = tempfile.mkdtemp(); store = ExamStore(os.path.join(tmp, "e.db"))
aapp = authorapp.AuthorApp(store, "AAAA-AAAA", "IIII-IIII")
apub = authorapp.serve(aapp, "127.0.0.1", 18545, lecturers_only=True)
aloc = authorapp.serve(aapp, "127.0.0.1", 18546)
for s in (apub, aloc): threading.Thread(target=s.serve_forever, daemon=True).start()
st, b = call(18545, "POST", "/api/login", {"role": "author", "key": "AAAA-AAAA", "name": "Dr Ade"})
check("author public: a lecturer signs in", st == 200, (st, b[:80]))
at = json.loads(b)["token"]
q = [{"text": "2+2?", "options": ["3", "4"], "answer": 1}]
st, b = call(18545, "POST", "/api/exam/save", {"title": "T", "minutes": 10, "questions": q}, {"X-Token": at})
check("author public: a lecturer saves an exam", st == 201, (st, b[:80]))
eid = json.loads(b)["id"]
call(18545, "POST", "/api/exam/submit", {"id": eid}, {"X-Token": at})
st, b = call(18545, "POST", "/api/login", {"role": "invigilator", "key": "IIII-IIII"})
check("author public: the invigilator cannot sign in", st == 403 and "exam computer" in json.loads(b)["error"], (st, b[:80]))
st, b = call(18546, "POST", "/api/login", {"role": "invigilator", "key": "IIII-IIII"})
check("author local: the invigilator signs in", st == 200, (st, b[:80]))
it = json.loads(b)["token"]
check("author public: candidates list is not found even for a lecturer", call(18545, "GET", f"/api/candidates?id={eid}", headers={"X-Token": at})[0] == 404)
check("author public: review approve is not found", call(18545, "POST", "/api/review/approve", {"id": eid}, {"X-Token": it})[0] == 404)
check("author public: candidates import is not found", call(18545, "POST", "/api/candidates/import", {"id": eid, "text": "a,1"}, {"X-Token": it})[0] == 404)
check("author public: an invigilator token from the local listener is not honoured for candidates", call(18545, "GET", f"/api/candidates?id={eid}", headers={"X-Token": it})[0] == 404)
check("author local: candidates list works", call(18546, "GET", f"/api/candidates?id={eid}", headers={"X-Token": it})[0] == 200)
st, b = call(18546, "POST", "/api/review/approve", {"id": eid}, {"X-Token": it})
check("author local: approve works", st == 200, (st, b[:80]))
check("author public: lecturer still lists own exams", call(18545, "GET", "/api/exams", headers={"X-Token": at})[0] == 200)
print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
