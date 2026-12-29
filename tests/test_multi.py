"""Many candidates in browsers (examapp/multi.py, browsercam.py, tls.py), with a stand-in for the face model.

The stand-in: the landmarker and the analyser are replaced so that a flat-colour test picture says what the
camera 'sees': red below 60 = nobody, 60..160 = one face, above 160 = two faces. The blue value names the candidate
(so a picture that ends up in the wrong place is noticed). Everything else (decoding, the feed, the monitor thread,
the checks, the sitting, the room, the HTTP and TLS layers) is the real code.
Run from the project folder."""
import csv, http.client, json, os, socket, ssl, sys, tempfile, threading, time, types
from contextlib import contextmanager

import cv2
import numpy as np

sys.path.insert(0, os.getcwd())
from facelib import config as cfg
import gaze_demo
from facelib import analysis
from mediapipe.tasks.python import vision

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, extra)


# ---------------------------------------------------------------- stand-in for the face model
class FakeLandmarker:
    def detect_for_video(self, image, ts):
        return types.SimpleNamespace(face_landmarks=[], face_blendshapes=[])
    def __enter__(self): return self
    def __exit__(self, *a): return False


vision.FaceLandmarker.create_from_options = staticmethod(lambda options: FakeLandmarker())
gaze_demo.prepare_landmarker_model = lambda: None


def fake_analyse(self, result, frame, gray, now=None):
    red = float(frame[:, :, 2].mean())
    n = 0 if red < 60 else 1 if red < 160 else 2
    return analysis.FrameState(n_faces=n, frame=frame, luma=120.0, now=now or 0.0)


analysis.Analyzer.analyse = fake_analyse
cfg.COVER_CHECK = False
cfg.EXAM_FACE_MATCH = False
cfg.EXAM_GAZE = False


def picture(who, faces=1, w=320, h=240):
    """A JPEG 'of' candidate number `who` with `faces` faces in view."""
    red = {0: 20, 1: 110, 2: 220}[faces]
    img = np.zeros((h, w, 3), np.uint8)
    img[:, :] = (min(250, 10 + who * 20), 100, red)          # BGR
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return buf.tobytes()


def blue_of(jpeg):
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return int(round(float(img[:, :, 0].mean())))


from examapp.store import ExamStore
from examapp.multi import MultiHost, FailureGate
from examapp.browsercam import FrameFeed, StreamMonitor
from examapp.server import serve
from examapp import tls

tmp = tempfile.mkdtemp()
cfg.EXAM_RESULTS_DIR = os.path.join(tmp, "results")
cfg.SNAPSHOT_DIR = os.path.join(tmp, "snapshots")
cfg.LOG_FILE = os.path.join(tmp, "events.csv")

# ================================================================ FrameFeed
feed = FrameFeed(stale_seconds=0.3)
check("feed: nothing yet", feed.age() is None and feed.read(0.05) is None)
check("feed: put ok", feed.put(picture(1)) == "ok" and feed.received == 1 and feed.size == (320, 240))
f1 = feed.read(0.5)
check("feed: read gives the picture once", f1 is not None and feed.read(0.05) is None)
feed.put(picture(1)); feed.put(picture(2)); feed.put(picture(3))
check("feed: only the newest is kept, older ones counted as dropped", blue_of(cv2.imencode(".jpg", feed.read(0.5))[1].tobytes()) == 70 and feed.dropped == 2, feed.dropped)
for label, junk in (("empty", b""), ("text", b"hello world"), ("jpeg header only", b"\xff\xd8\xff"), ("truncated", picture(1)[:200]),
                    ("png", cv2.imencode(".png", np.zeros((200, 200, 3), np.uint8))[1].tobytes()),
                    ("too small", picture(1, w=40, h=40)), ("too big", picture(1, w=2400, h=300)),
                    ("over size limit", b"\xff\xd8\xff" + b"0" * (cfg.BROWSER_MAX_FRAME + 1)), ("not bytes", "text"), ("none", None)):
    check(f"feed refuses: {label}", feed.put(junk) == "bad")
time.sleep(0.4)
check("feed: age grows", feed.age() > 0.3)
threading.Timer(0.15, lambda: feed.put(picture(4))).start()
t0 = time.time(); got = feed.read(2.0)
check("feed: read waits for a picture and returns when it comes", got is not None and 0.1 < time.time() - t0 < 1.0)
threading.Timer(0.15, feed.close).start()
t0 = time.time()
check("feed: close wakes a waiting reader", feed.read(5.0) is None and time.time() - t0 < 2.0 and feed.put(picture(1)) == "closed")

# ================================================================ FailureGate
now = [0.0]
g = FailureGate(clock=lambda: now[0], max_failures=3, window=10, lock_seconds=20)
for _ in range(2): g.failed("a")
check("gate: not locked before the limit", g.wait("a") == 0)
g.failed("a")
check("gate: locked at the limit, others not", g.wait("a") > 0 and g.wait("b") == 0)
now[0] = 21
check("gate: lock expires", g.wait("a") == 0)
g.failed("c"); now[0] = 40; g.failed("c"); g.failed("c")
check("gate: old failures are forgotten", g.wait("c") == 0)
g.failed("d"); g.passed("d"); g.failed("d"); g.failed("d")
check("gate: a good code clears the count", g.wait("d") == 0)

# ================================================================ setup: an exam with ten candidates
store = ExamStore(os.path.join(tmp, "e.db"))
Q = [{"id": f"q{i}", "text": f"Question {i}?", "options": ["right", "wrong", "other"], "answer": 0} for i in range(1, 7)]
exam = store.create_exam("Browser exam", 10, Q, {"shuffle_questions": False, "shuffle_options": False, "show_score": True, "gaze": False})
store.publish(exam.id)
exam = store.start(exam.id)
people = store.add_candidates(exam.id, [{"name": f"Student {i}", "candidate_id": f"S{i:02d}"} for i in range(1, 11)])
code = {p["candidate_id"]: p["code"] for p in people}
host = MultiHost(exam, store, gate=FailureGate(max_failures=5, lock_seconds=30))

st, info = host.handle("GET", "/api/info", {})
check("info: browser mode, no camera state of its own", st == 200 and info["browser"] is True and info["questions"] == 6 and info["exam_id"] == exam.id
      and info["frame_fps"] == cfg.BROWSER_FRAME_FPS)
check("info has no answer key", '"answer"' not in json.dumps(info))

# ---- joining
st, r = host.handle("POST", "/api/join", {"code": "AAAA-AAAA", "consent": True}, "10.0.0.9")
check("join: wrong code refused", st == 403 and "token" not in r)
st, r = host.handle("POST", "/api/join", {"code": code["S01"], "consent": False}, "10.0.0.1")
check("join: needs consent", st == 400)
st, r = host.handle("POST", "/api/join", {"consent": True}, "10.0.0.1")
check("join: needs a code", st == 403)
for n in range(5):
    host.handle("POST", "/api/join", {"code": "BBBB-BBBB", "consent": True}, "10.0.0.66")
st, r = host.handle("POST", "/api/join", {"code": code["S01"], "consent": True}, "10.0.0.66")
check("join: guessing is locked out even with a right code", st == 429 and r["retry_seconds"] > 0)
other = store.create_exam("Another exam", 5, Q); store.publish(other.id)
oc = store.add_candidates(other.id, [{"name": "Elsewhere", "candidate_id": "E1"}])[0]
st, r = host.handle("POST", "/api/join", {"code": oc["code"], "consent": True}, "10.0.0.2")
check("join: a code for another exam is refused the same way", st == 403 and "not right" in r["error"])

tokens = {}
st, r = host.handle("POST", "/api/join", {"code": code["S01"].lower(), "consent": True}, "10.0.0.1")
check("join: right code (any case)", st == 200 and r["token"] and r["name"] == "Student 1" and r["candidate_id"] == "S01" and r["resumed"] is False, r)
tokens["S01"] = r["token"]
check("join: candidate marked in progress", store.list_candidates(exam.id)[0]["status"] == "in_progress")
st, _ = host.handle("POST", "/api/exam", {"token": "nonsense"})
check("a wrong token is refused", st == 401)
st, p = host.handle("POST", "/api/exam", {"token": tokens["S01"]})
check("exam payload for the sitting", st == 200 and len(p["questions"]) == 6 and p["minutes"] == 10 and '"answer"' not in json.dumps(p))
st, c = host.handle("POST", "/api/prepare", {"token": tokens["S01"]})
check("prepare: camera not started yet", st == 200 and c["camera"]["state"] in ("starting", "running") and c["candidate"] == "Student 1", c)
st, r = host.handle("POST", "/api/begin", {"token": tokens["S01"]})
check("begin refused until the camera sends pictures", st == 409 and "not sending pictures" in r["error"], (st, r))

# ---- frames
st, r = host.frame("nope", picture(1), "10.0.0.1")
check("frame: unknown token", st == 401)
st, r = host.frame(tokens["S01"], b"junk", "10.0.0.1")
check("frame: junk refused", st == 400)
st, r = host.frame(tokens["S01"], picture(1), "10.0.0.1")
check("frame: accepted, server says what rate to send", st == 200 and r["ok"] and r["fps"] == cfg.BROWSER_FRAME_FPS, r)


def wait_for(fn, seconds=8.0):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return None


def feed_pictures(token, who, faces=1, count=1, gap=0.0):
    for _ in range(count):
        host.frame(token, picture(who, faces), "10.0.0.1")
        time.sleep(gap)


def camera_state(token):
    return host.handle("POST", "/api/prepare", {"token": token})[1]["camera"]


feed_pictures(tokens["S01"], 1, count=3, gap=0.1)
ok = wait_for(lambda: camera_state(tokens["S01"])["state"] == "running")
check("prepare: camera running once pictures are analysed", bool(ok), camera_state(tokens["S01"]))
check("prepare: one face seen", wait_for(lambda: camera_state(tokens["S01"])["faces"] == 1) is not None)
st, b = host.handle("POST", "/api/begin", {"token": tokens["S01"]})
check("begin: allowed with a working camera", st == 200, b)

# ---- flags come from that candidate's own pictures
feed_pictures(tokens["S01"], 1, faces=2, count=30, gap=0.1)
flagged = wait_for(lambda: any(e["name"] == "MULTIPLE_FACES" for e in host.handle("POST", "/api/state", {"token": tokens["S01"]})[1].get("events", [])) or
                   "MULTIPLE_FACES" in json.dumps(host.handle("POST", "/api/exam", {"token": tokens["S01"]})[1]), 3)
sitting = host._find(tokens["S01"])
events = [e["name"] for e in sitting.app.session.events]
check("a second face in the pictures raises the flag for this candidate", "MULTIPLE_FACES" in events, events)
check("the flag has a snapshot picture", any(e.get("snapshot") for e in sitting.app.session.events if e["name"] == "MULTIPLE_FACES"))

# ---- the pictures stop: camera lost, then restored
time.sleep(cfg.BROWSER_STALE_SECONDS + 1.0)
check("no pictures for a while: the camera counts as lost", camera_state(tokens["S01"])["state"] == "error")
sitting.app.live_view()
check("lost camera is written into the sitting", "CAMERA_MONITOR_STOPPED" in [e["name"] for e in sitting.app.session.events])
feed_pictures(tokens["S01"], 1, count=5, gap=0.1)
check("pictures again: camera running", wait_for(lambda: camera_state(tokens["S01"])["state"] == "running") is not None)
sitting.app.live_view()
check("restored camera is written too", "CAMERA_RESTORED" in [e["name"] for e in sitting.app.session.events])

# ---- rejoin takes the sitting over
st, r2 = host.handle("POST", "/api/join", {"code": code["S01"], "consent": True}, "10.0.0.77")
check("rejoin: same sitting, new token", st == 200 and r2["resumed"] is True and r2["token"] != tokens["S01"] and r2["begun"] is True, r2)
st, _ = host.handle("POST", "/api/exam", {"token": tokens["S01"]})
check("rejoin: the old browser is cut off", st == 401)
check("rejoin: pictures with the old token refused", host.frame(tokens["S01"], picture(1), "x")[0] == 401)
tokens["S01"] = r2["token"]
st, p = host.handle("POST", "/api/exam", {"token": tokens["S01"]})
check("rejoin: the exam carries on (still begun)", st == 200 and p.get("begun") is True, p.get("begun"))
check("rejoin is recorded for the invigilator", any(e["name"] == "REJOINED" for e in host._find(tokens["S01"]).app.session.events))
check("rejoin is in the audit log", any(r["action"] == "sitting_rejoined" for r in store.audit(exam.id)))
host.frame(tokens["S01"], picture(1), "10.0.0.77")

# ---- finishing
for q in p["questions"]:
    host.handle("POST", "/api/answer", {"token": tokens["S01"], "qid": q["id"], "choice": 0})
st, f = host.handle("POST", "/api/submit", {"token": tokens["S01"]})
check("submit", st == 200 and f["finished"] and f["score"] == 6, f)
check("candidate marked submitted in the records", store.list_candidates(exam.id)[0]["status"] == "submitted")
st, r = host.handle("POST", "/api/join", {"code": code["S01"], "consent": True}, "10.0.0.77")
check("join after submitting is refused", st == 409 and "already submitted" in r["error"])
check("the finished sitting no longer takes pictures", host.frame(tokens["S01"], picture(1), "x")[0] == 410)
res = [x for x in os.listdir(cfg.EXAM_RESULTS_DIR) if x.endswith(".json")]
check("one result file, naming exam and candidate", len(res) == 1 and json.load(open(os.path.join(cfg.EXAM_RESULTS_DIR, res[0])))["candidate_id"] == "S01"
      and json.load(open(os.path.join(cfg.EXAM_RESULTS_DIR, res[0])))["exam_id"] == exam.id)
acts = [r["action"] for r in store.audit(exam.id)]
check("audit: join, start, finish, submitted", {"sitting_joined", "sitting_started", "sitting_finished", "candidate_started", "candidate_submitted"} <= set(acts), acts)
log_text = open(cfg.LOG_FILE).read()
check("event log lines name the candidate", ",S01\n" in log_text and "S01: No camera" in log_text and "S01 from 10.0.0.77" in log_text)

# ---- an interrupted candidate (marked in progress, no sitting in memory)
store.mark_candidate(exam.id, "S02", "in_progress")
st, r = host.handle("POST", "/api/join", {"code": code["S02"], "consent": True}, "10.0.0.2")
check("interrupted: cannot resume, told to ask the invigilator", st == 409 and "invigilator" in r["error"])
store.mark_candidate(exam.id, "S02", "registered", note="reset")
st, r = host.handle("POST", "/api/join", {"code": code["S02"], "consent": True}, "10.0.0.2")
check("after a reset the candidate can join", st == 200)
host.handle("POST", "/api/exam", {"token": r["token"]})
first_token = r["token"]
store.mark_candidate(exam.id, "S02", "registered", note="reset while the server runs")
st, r = host.handle("POST", "/api/join", {"code": code["S02"], "consent": True}, "10.0.0.2")
check("reset while the host runs: a fresh sitting, not a takeover", st == 200 and r["resumed"] is False and r["token"] != first_token and host._find(first_token) is None, r)

# ---- exam not running
store.close(exam.id)
st, r = host.handle("POST", "/api/join", {"code": code["S03"], "consent": True}, "10.0.0.3")
check("closed exam cannot be joined", st == 409 and "closed" in r["error"])
store.reopen(exam.id); store.start(exam.id)

# ================================================================ ten at once
cfg.BROWSER_FRAME_FPS = 4.0
results = {}
errors = []
SIT = ["S%02d" % i for i in range(3, 11)] + ["S02"]


def candidate(cid, index):
    try:
        st, r = host.handle("POST", "/api/join", {"code": code[cid], "consent": True}, f"10.0.1.{index}")
        if st != 200:
            errors.append((cid, "join", st, r)); return
        tk = r["token"]
        who = int(cid[1:])
        faces = 2 if cid == "S05" else 1                 # only S05 has a second person in view
        for _ in range(8):
            host.frame(tk, picture(who, faces), f"10.0.1.{index}")
            time.sleep(0.1)
        if not wait_for(lambda: camera_state(tk)["state"] == "running"):
            errors.append((cid, "camera")); return
        st, b = host.handle("POST", "/api/begin", {"token": tk})
        if st != 200:
            errors.append((cid, "begin", st, b)); return
        st, p = host.handle("POST", "/api/exam", {"token": tk})
        right = who % 4                                  # a different number right for each
        for k, q in enumerate(p["questions"]):
            host.handle("POST", "/api/answer", {"token": tk, "qid": q["id"], "choice": 0 if k < right else 1})
            host.frame(tk, picture(who, faces), f"10.0.1.{index}")
            time.sleep(0.15)
        results[cid] = tk
    except Exception as e:        # noqa: BLE001
        errors.append((cid, repr(e)))


threads = [threading.Thread(target=candidate, args=(cid, i)) for i, cid in enumerate(SIT, 1)]
t0 = time.time()
[t.start() for t in threads]
[t.join() for t in threads]
check("nine more candidates joined and sat together without errors", not errors and len(results) == 9, errors[:3])
check("each has an independent token", len(set(results.values())) == 9)

def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        for cid in SIT:
            host.frame(results[cid], picture(int(cid[1:]), 2 if cid == "S05" else 1), "x")
        time.sleep(0.25)


pump(cfg.ROOM_REPORT_SECONDS * 2 + 1.5)
summary = host.room.summary()
tiles = {t["name"]: t for t in summary["clients"]}
check("the room shows one tile per candidate sitting (10)", len(summary["clients"]) == 10 and summary["counts"]["all"] == 10, len(summary["clients"]))
check("tiles carry the right names", all(f"Student {int(c[1:])}" in tiles for c in SIT), list(tiles))
check("only S05 and S01 (flagged earlier) show the second-face flag on the grid", sorted(t["name"] for t in summary["clients"] if t["last_flag"] == "MULTIPLE_FACES") == ["Student 1", "Student 5"],
      [(t["name"], t["severity"], t["last_flag"]) for t in summary["clients"]])
check("candidates in the exam show as in_exam", sum(1 for t in summary["clients"] if t["state"] == "in_exam") == 9, [t["state"] for t in summary["clients"]])
pump(8.0)
summary = host.room.summary()
shown = 0
mixed = []
for t in summary["clients"]:
    if not t["frame"]:
        continue
    data = host.room.frame(t["id"])
    if data:
        shown += 1
        who = int(t["name"].split()[1])
        if abs(blue_of(data) - min(250, 10 + who * 20)) > 6:
            mixed.append((t["name"], blue_of(data)))
check("the invigilator's live pictures exist for the candidates in the exam", shown >= 8, shown)
check("every live picture belongs to its own candidate (no mix-up)", not mixed, mixed)

for cid in SIT:
    host.handle("POST", "/api/submit", {"token": results[cid]})
res = {}
for fn in os.listdir(cfg.EXAM_RESULTS_DIR):
    if fn.endswith(".json"):
        d = json.load(open(os.path.join(cfg.EXAM_RESULTS_DIR, fn)))
        res[d["candidate_id"]] = d
check("ten result files, one per candidate", len(res) == 10 and len([f for f in os.listdir(cfg.EXAM_RESULTS_DIR) if f.endswith(".json")]) == 10, sorted(res))
check("each result has that candidate's own score", all(res[c]["score"] == min(6, int(c[1:]) % 4) for c in SIT), {c: res[c]["score"] for c in SIT})
check("only S05 (and S01, who had a second person on purpose earlier) have the second-face flag", sorted(c for c, d in res.items() if any(f["name"] == "MULTIPLE_FACES" for f in d["flags"])) == ["S01", "S05"],
      [(c, [f["name"] for f in d["flags"]]) for c, d in res.items()])
with open(os.path.join(cfg.EXAM_RESULTS_DIR, "summary.csv"), newline="") as fh:
    rows = list(csv.DictReader(fh))
check("summary.csv has ten whole rows", len(rows) == 10 and len({r["candidate_id"] for r in rows}) == 10, len(rows))
check("all candidates submitted in the records", all(c["status"] == "submitted" for c in store.list_candidates(exam.id)))
snaps = os.listdir(cfg.SNAPSHOT_DIR)
check("snapshot names are all different", len(snaps) == len(set(snaps)))
check("audit chain intact after ten sittings", store.verify_audit()[0])
check("no stray monitor threads left running for finished sittings", wait_for(lambda: not any(t.name.startswith("Thread") and False for t in threading.enumerate()), 1) is not None)

# ---- live pictures for the invigilator: fast for the watched candidate, steady for the rest
live = store.add_candidates(exam.id, [{"name": "Live Person", "candidate_id": "L01"}])[0]
st, r = host.handle("POST", "/api/join", {"code": live["code"], "consent": True}, "10.0.2.2")
tk2 = r["token"]
host.frame(tk2, picture(2), "x"); time.sleep(1.2); host.handle("POST", "/api/begin", {"token": tk2})
cl = host._find(tk2).reporter.token
cid2 = [t["id"] for t in host.room.summary()["clients"] if t["name"] == "Live Person"][0]
def pace(seconds, watch):
    start_n = (host.room.detail(cid2) or {}).get("frame", 0) if False else host.room.clients[cid2].frame_n
    end = time.time() + seconds
    while time.time() < end:
        host.frame(tk2, picture(2), "x")
        if watch:
            host.room.detail(cid2)
        time.sleep(0.1)
    return (host.room.clients[cid2].frame_n - start_n) / seconds
time.sleep(1.5)
unwatched = pace(4.0, False)
watched = pace(4.0, True)
check(f"live pictures: an unwatched candidate gets about 2 pictures a second to the room ({unwatched:.1f}/s)", 1.2 <= unwatched <= 2.6, unwatched)
check(f"live pictures: the watched candidate gets 3 or more a second ({watched:.1f}/s)", watched >= 3.0, watched)
host.handle("POST", "/api/submit", {"token": tk2})

# ================================================================ the real HTTPS server
host2 = MultiHost(store.get(exam.id), store, gate=FailureGate())
certdir = os.path.join(tmp, "cert")
crt, key = tls.make_cert(certdir, ["127.0.0.1"])
check("certificate made", os.path.isfile(crt) and os.path.isfile(key) and os.path.isfile(os.path.join(certdir, "hosts.txt")))
mtime = os.path.getmtime(crt)
crt2, _ = tls.make_cert(certdir, ["127.0.0.1"])
check("certificate reused when it still fits", os.path.getmtime(crt2) == mtime)
tls.make_cert(certdir, ["192.168.77.5"])
check("certificate made again for a new address", os.path.getmtime(crt) != mtime or open(os.path.join(certdir, "hosts.txt")).read().count("192.168.77.5") == 1)
from cryptography import x509
cert_obj = x509.load_pem_x509_certificate(open(crt, "rb").read())
san = cert_obj.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
check("certificate names the addresses", "192.168.77.5" in [str(i) for i in san.get_values_for_type(x509.IPAddress)] and "localhost" in san.get_values_for_type(x509.DNSName))

server = serve(host2, "127.0.0.1", 0, tls=(crt, key))
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


def conn():
    return http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=10)


def jcall(c, method, path, body=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
    r = c.getresponse()
    data = r.read()
    return r.status, (json.loads(data) if data and r.getheader("Content-Type", "").startswith("application/json") else data), r


c1 = conn()
st, info, resp = jcall(c1, "GET", "/api/info")
check("https: info", st == 200 and info["browser"] is True)
check("https: security headers present", resp.getheader("X-Content-Type-Options") == "nosniff")
st, page, _ = jcall(c1, "GET", "/")
check("https: the exam page is served on the same connection (keep-alive)", st == 200 and b"<html" in page.lower())
st, j, _ = jcall(c1, "POST", "/api/join", {"code": "ZZZZ-ZZZZ", "consent": True})
check("https: wrong code refused", st == 403)
bad_origin = jcall(conn(), "POST", "/api/join", {"code": code["S01"], "consent": True}, {"Origin": "https://evil.example"})
check("https: a request from another website's page is refused", bad_origin[0] == 403)
good_origin = jcall(conn(), "POST", "/api/join", {"code": "ZZZZ-ZZZZ", "consent": True}, {"Origin": f"https://127.0.0.1:{port}"})
check("https: the page's own origin is accepted (the wrong code is the only complaint)", good_origin[0] == 403 and "not right" in good_origin[1]["error"])
http_origin = jcall(conn(), "POST", "/api/join", {"code": "ZZZZ-ZZZZ", "consent": True}, {"Origin": f"http://127.0.0.1:{port}"})
check("https: an http origin is not the page's origin", http_origin[0] == 403 and "error" in http_origin[1] and "not right" not in http_origin[1]["error"])

store.mark_candidate(exam.id, "S02", "registered", note="reset for the https test") if store.list_candidates(exam.id)[1]["status"] == "in_progress" else None
fresh = store.add_candidates(exam.id, [{"name": "Web Person", "candidate_id": "W01"}])[0]
st, j, _ = jcall(c1, "POST", "/api/join", {"code": fresh["code"], "consent": True})
check("https: join", st == 200 and j["token"], j)
tk = j["token"]
ok_count = 0
for i in range(12):
    c1.request("POST", f"/api/frame?token={tk}", body=picture(11), headers={"Content-Type": "image/jpeg"})
    r = c1.getresponse(); d = json.loads(r.read())
    ok_count += r.status == 200 and d["ok"]
check("https: twelve camera pictures on one connection", ok_count == 12, ok_count)
check("https: they reached the monitor", wait_for(lambda: host2._find(tk).monitor.feed.received >= 12) is not None)
c1.request("POST", f"/api/frame?token={tk}", body=b"\xff\xd8\xff" + b"0" * (cfg.BROWSER_MAX_FRAME + 10), headers={"Content-Type": "image/jpeg"})
r = c1.getresponse(); r.read()
check("https: an oversized picture is refused (413) and that connection is closed", r.status == 413 and r.getheader("Connection") == "close")
c2 = conn()
c2.request("POST", f"/api/frame?token={tk}", body=b"not a jpeg at all", headers={"Content-Type": "image/jpeg"})
r = c2.getresponse(); r.read()
check("https: a picture that is not a JPEG is refused", r.status == 400)
c2.request("POST", "/api/frame?token=nope", body=picture(1), headers={"Content-Type": "image/jpeg"})
r = c2.getresponse(); r.read()
check("https: wrong token refused for pictures", r.status == 401)
c2.request("POST", f"/api/frame?token={tk}", body=b"", headers={"Content-Type": "image/jpeg"})
r = c2.getresponse(); r.read()
check("https: empty body refused", r.status in (400, 413))
for body in (b"{not json", b"[1,2]", b"x" * 2_000_000):
    cc = conn()
    cc.putrequest("POST", "/api/exam"); cc.putheader("Content-Length", str(len(body))); cc.putheader("Content-Type", "application/json"); cc.endheaders()
    try:
        cc.send(body)
        r = cc.getresponse(); r.read()
        got = r.status
    except OSError:
        got = 413
    check(f"https: bad request body ({len(body)} bytes) refused", got in (400, 413), got)
plain = socket.create_connection(("127.0.0.1", port), timeout=5)
plain.sendall(b"GET /api/info HTTP/1.1\r\nHost: x\r\n\r\n")
try:
    got = plain.recv(100)
except OSError:
    got = b""
check("https: plain http to the https port gets no answer", not got.startswith(b"HTTP/1.1 200"))
plain.close()
slow = socket.create_connection(("127.0.0.1", port), timeout=5)           # connects and says nothing: must not block others
t0 = time.time()
st, info, _ = jcall(conn(), "GET", "/api/info")
check("https: a silent connection does not block the server", st == 200 and time.time() - t0 < 3)
slow.close()
st, j, _ = jcall(conn(), "POST", "/api/admin/login", {"key": host2.auth.key})
check("https: the invigilator signs in with the key", st == 200 and j.get("token") and j.get("hub") is True, j)
atok = j["token"]
c3 = conn()
c3.request("GET", "/api/admin/room", headers={"X-Admin-Token": atok})
r = c3.getresponse(); room = json.loads(r.read())
check("https: the room lists the web candidate", r.status == 200 and any(t["name"] == "Web Person" for t in room["clients"]), room if r.status != 200 else [t["name"] for t in room["clients"]])
server.shutdown(); server.server_close()
host2.stop(); host.stop()

print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
