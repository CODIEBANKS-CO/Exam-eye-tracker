"""Tests of the exam records (examapp/store.py). Run from the project folder."""
import json, os, sqlite3, sys, tempfile, threading

sys.path.insert(0, os.getcwd())
from facelib import config as cfg
from examapp.store import (ExamNotFound, ExamStateError, ExamStore, StoreError, STATUSES, TRANSITIONS, RULE_NAMES)

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, extra)


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc as e:
        return str(e)
    except Exception as e:                      # wrong kind of error
        return None
    return None


Q = [{"id": "a", "text": "2+2?", "options": ["3", "4", "5"], "answer": 1},
     {"id": "b", "text": "Capital of France?", "options": ["Paris", "Rome"], "answer": 0}]
tick = [1000.0]


def clock():
    tick[0] += 1
    return tick[0]


s = ExamStore(":memory:", clock=clock)

# ---- create and read
e = s.create_exam("Maths", 30, Q, {"show_score": False})
check("create: draft with id", e.status == "draft" and e.id.startswith("EX-") and len(e.id) == 9, e.id)
check("create: questions kept in order", [q.id for q in e.questions] == ["a", "b"] and e.questions[0].answer == 1)
check("create: rules kept", e.rules == {"show_score": False} and e.minutes == 30.0)
check("get by lowercase id", s.get(e.id.lower()).id == e.id)
check("get unknown", raises(ExamNotFound, s.get, "EX-NOPE22") is not None)
check("id alphabet has no confusing letters", all(c not in "O0I1" for c in e.id[3:]))
check("exists", s.exists(e.id) and not s.exists("EX-ZZZZZZ"))
check("rule(): own setting wins", e.rule("show_score") is False)
check("rule(): open rule follows the program", e.rule("gaze") == cfg.EXAM_GAZE)

# ---- validation
bad = [("no title", dict(title=" ", minutes=10)), ("title long", dict(title="x" * 200, minutes=10)),
       ("minutes 0", dict(title="t", minutes=0)), ("minutes neg", dict(title="t", minutes=-5)),
       ("minutes huge", dict(title="t", minutes=100000)), ("minutes bool", dict(title="t", minutes=True)),
       ("minutes text", dict(title="t", minutes="20")),
       ("rule unknown", dict(title="t", minutes=5, rules={"fly": True})),
       ("rule not bool", dict(title="t", minutes=5, rules={"gaze": "yes"})),
       ("rules not dict", dict(title="t", minutes=5, rules=[1])),
       ("one option", dict(title="t", minutes=5, questions=[{"text": "q", "options": ["x"], "answer": 0}])),
       ("answer out of range", dict(title="t", minutes=5, questions=[{"text": "q", "options": ["x", "y"], "answer": 2}])),
       ("answer bool", dict(title="t", minutes=5, questions=[{"text": "q", "options": ["x", "y"], "answer": True}])),
       ("dup options", dict(title="t", minutes=5, questions=[{"text": "q", "options": ["x", "x"], "answer": 0}])),
       ("dup ids", dict(title="t", minutes=5, questions=[{"id": "z", "text": "q", "options": ["x", "y"], "answer": 0}] * 2)),
       ("question not object", dict(title="t", minutes=5, questions=["hello"])),
       ("questions not list", dict(title="t", minutes=5, questions="hello")),
       ("text too long", dict(title="t", minutes=5, questions=[{"text": "q" * 5000, "options": ["x", "y"], "answer": 0}])),
       ("too many questions", dict(title="t", minutes=5, questions=[{"text": f"q{i}", "options": ["x", "y"], "answer": 0} for i in range(501)]))]
before = len(s.list_exams())
for name, kw in bad:
    check(f"create refuses: {name}", raises(StoreError, s.create_exam, **kw) is not None)
check("refused creates leave nothing behind", len(s.list_exams()) == before)

# ---- ids assigned to questions without one, never clashing
e2 = s.create_exam("Auto ids", 10, [{"text": "one", "options": ["a", "b"], "answer": 0},
                                    {"id": "q1", "text": "two", "options": ["a", "b"], "answer": 1},
                                    {"text": "three", "options": ["a", "b"], "answer": 0}])
ids = [q.id for q in e2.questions]
check("auto ids unique and keep given ones", len(set(ids)) == 3 and "q1" in ids and ids[1] == "q1", ids)

# ---- draft edits
e = s.update_exam(e.id, title="Maths II", minutes=45, rules={"gaze": False}, description="Part two")
check("update: title/minutes/description", (e.title, e.minutes, e.description) == ("Maths II", 45.0, "Part two"))
check("update: rules merged", e.rules == {"show_score": False, "gaze": False}, e.rules)
e = s.update_exam(e.id, rules={"show_score": None})
check("update: None opens a rule", e.rules == {"gaze": False}, e.rules)
check("update: nothing to change is fine", s.update_exam(e.id).title == "Maths II")
check("update refuses bad minutes", raises(StoreError, s.update_exam, e.id, minutes=0) is not None)
check("update leaves data after refusal", s.get(e.id).minutes == 45.0)
e = s.set_questions(e.id, Q + [{"text": "New?", "options": ["y", "n"], "answer": 0}])
check("set_questions replaces", [q.id for q in e.questions] == ["a", "b", "q1"], [q.id for q in e.questions])
check("set_questions refuses bad and keeps old", raises(StoreError, s.set_questions, e.id, [{"text": ""}]) is not None
      and len(s.get(e.id).questions) == 3)

# ---- publishing needs a ready exam
empty = s.create_exam("Empty", 10)
check("publish refuses an exam without questions", "no questions" in (raises(StoreError, s.publish, empty.id) or ""))
check("empty stays draft", s.get(empty.id).status == "draft")

# ---- lifecycle
x = s.create_exam("Life", 20, Q)
for want in ("published", "running", "closed", "results"):
    x = s.set_status(x.id, want)
    check(f"lifecycle -> {want}", x.status == want)
check("times recorded", x.published_at and x.started_at and x.closed_at)
for old in STATUSES:                                         # every move not in the table is refused
    for new in STATUSES:
        if new == old or new in TRANSITIONS[old]:
            continue
        y = s.create_exam("T", 5, Q)
        path = {"draft": [], "published": ["published"], "running": ["published", "running"],
                "closed": ["published", "running", "closed"], "results": ["published", "running", "closed", "results"]}[old]
        for step in path:
            s.set_status(y.id, step)
        err = raises(ExamStateError, s.set_status, y.id, new)
        check(f"refused: {old} -> {new}", err is not None and s.get(y.id).status == old, err)
check("unknown status", raises(StoreError, s.set_status, x.id, "flying") is not None)
y = s.create_exam("Back", 5, Q)
s.publish(y.id)
check("unpublish returns to draft", s.unpublish(y.id).status == "draft")
s.publish(y.id); s.start(y.id); s.close(y.id)
y = s.reopen(y.id)
check("reopen: closed -> published, closed_at cleared", y.status == "published" and y.closed_at is None)
first_start = s.start(y.id).started_at
s.close(y.id); s.reopen(y.id)
check("started_at keeps the first start", s.start(y.id).started_at == first_start)

# ---- locked after publishing
p = s.create_exam("Locked", 5, Q)
s.publish(p.id)
for what, fn in (("update", lambda: s.update_exam(p.id, title="x")), ("questions", lambda: s.set_questions(p.id, Q)),
                 ("delete", lambda: s.delete_exam(p.id))):
    check(f"published exam refuses {what}", raises(ExamStateError, fn) is not None)
check("published exam unchanged", s.get(p.id).title == "Locked" and len(s.get(p.id).questions) == 2)
s.unpublish(p.id)
check("a once-published draft cannot be deleted", "kept for the record" in (raises(ExamStateError, s.delete_exam, p.id) or ""))
d = s.create_exam("Gone", 5, Q)
s.delete_exam(d.id)
check("a fresh draft can be deleted", not s.exists(d.id))
check("questions deleted with the exam", s._db.execute("SELECT COUNT(*) FROM questions WHERE exam_id = ?", (d.id,)).fetchone()[0] == 0)

# ---- use_for_exam
u = s.create_exam("Use", 5, Q)
check("use: draft refused", "Publish it first" in (raises(ExamStateError, s.use_for_exam, u.id) or ""))
s.publish(u.id)
check("use: published -> running", s.use_for_exam(u.id).status == "running")
check("use: running stays running", s.use_for_exam(u.id).status == "running")
s.close(u.id)
check("use: closed refused", "Reopen" in (raises(ExamStateError, s.use_for_exam, u.id) or ""))

# ---- duplicate
c = s.duplicate(u.id)
check("duplicate: draft copy with same questions", c.status == "draft" and c.id != u.id and c.title.endswith("(copy)")
      and [(q.id, q.text, q.options, q.answer) for q in c.questions] == [(q.id, q.text, q.options, q.answer) for q in s.get(u.id).questions])

# ---- import
data = {"title": "From file", "questions": Q}
i1, made1 = s.import_data(data)
i2, made2 = s.import_data(json.loads(json.dumps(data)))
check("import: same content imported once", made1 and not made2 and i1.id == i2.id)
i3, made3 = s.import_data({"title": "From file", "questions": Q[:1]})
check("import: different content is a new exam", made3 and i3.id != i1.id)
i4, made4 = s.import_data(data, minutes=45)
check("import: different time is a new exam", made4 and i4.minutes == 45.0)
check("import refuses junk", all(raises(StoreError, s.import_data, d_) is not None for d_ in
                                 ({}, {"questions": []}, {"questions": "x"}, [1], "x")))
tmpd = tempfile.mkdtemp()
fpath = os.path.join(tmpd, "q.json")
open(fpath, "w").write(json.dumps(data))
f1, fm = s.import_file(fpath)
check("import_file same content as import_data", f1.id == i1.id and not fm)
open(os.path.join(tmpd, "bad.json"), "w").write("{not json")
check("import_file: invalid JSON", "not valid JSON" in (raises(StoreError, s.import_file, os.path.join(tmpd, "bad.json")) or ""))
check("import_file: missing file", "Cannot open" in (raises(StoreError, s.import_file, os.path.join(tmpd, "nope.json")) or ""))
r, _ = s.import_data({"title": "Ruled", "questions": Q, "rules": {"gaze": False}})
check("import takes rules from the file", r.rules == {"gaze": False})
check("import refuses bad rules in the file", raises(StoreError, s.import_data, {"title": "R2", "questions": Q, "rules": {"zzz": 1}}) is not None)

# ---- listing
rows = s.list_exams()
check("list: newest first and counts questions", rows[0]["created"] >= rows[-1]["created"] and all("questions" in r for r in rows))
check("list by status", all(r["status"] == "draft" for r in s.list_exams("draft")) and raises(StoreError, s.list_exams, "x") is not None)

# ---- hostile text stays text
evil = "Robert'); DROP TABLE exams;--"
h = s.create_exam(evil, 5, [{"text": evil, "options": [evil, "<script>alert(1)</script>"], "answer": 1}])
check("sql in text is just text", s.get(h.id).title == evil and s.get(h.id).questions[0].options[0] == evil
      and s._db.execute("SELECT COUNT(*) FROM exams").fetchone()[0] > 5)
check("unicode survives", s.create_exam("Éxamen – 試験", 5, [{"text": "¿Qué?", "options": ["sí", "no"], "answer": 0}]).title == "Éxamen – 試験")

# ---- audit log
log = s.audit(limit=1000)
actions = [r["action"] for r in log]
check("audit: has creates, publishes, starts, closes", {"create", "publish", "start", "close", "update"} <= set(actions), set(actions))
check("audit: newest first", all(log[i]["seq"] > log[i + 1]["seq"] for i in range(len(log) - 1)))
check("audit: per exam", all(r["exam_id"] == x.id for r in s.audit(x.id)) and len(s.audit(x.id)) >= 5)
check("audit: refused moves are not logged", not any(r["action"] == "start" for r in s.audit(empty.id)))
check("audit: deleted exam's history stays", any(r["action"] == "delete" and r["exam_id"] == d.id for r in s.audit()))
s.log_event("sitting_started", u.id, "candidate c1", actor="exam-app")
check("audit: log_event", s.audit(u.id)[0]["action"] == "sitting_started" and s.audit(u.id)[0]["actor"] == "exam-app")
ok, n = s.verify_audit()
check("audit chain verifies", ok and n == len(s.audit(limit=100000)), (ok, n))

# ---- tampering is detected
path = os.path.join(tempfile.mkdtemp(), "e.db")
t = ExamStore(path, clock=clock)
a1 = t.create_exam("A", 5, Q); t.publish(a1.id); t.start(a1.id)
check("fresh file verifies", t.verify_audit()[0])
t.disconnect()
raw = sqlite3.connect(path)
raw.execute("UPDATE audit SET detail = 'nothing happened' WHERE action = 'publish'")
raw.commit(); raw.close()
t = ExamStore(path, clock=clock)
ok, why = t.verify_audit()
check("edited row detected", not ok and "changed" in why, why)
t.disconnect()
raw = sqlite3.connect(path)
raw.execute("UPDATE audit SET detail = 'published -> running' WHERE action = 'publish'")   # undo the edit
raw.commit()
raw.execute("DELETE FROM audit WHERE action = 'publish'")
raw.commit(); raw.close()
t = ExamStore(path, clock=clock)
ok, why = t.verify_audit()
check("removed row detected", not ok and "removed" in why, why)
t.disconnect()

# ---- persistence and versions
path2 = os.path.join(tempfile.mkdtemp(), "p.db")
t = ExamStore(path2)
pid = t.create_exam("Kept", 12, Q, {"gaze": False}).id
t.publish(pid)
t.disconnect()
t = ExamStore(path2)
k = t.get(pid)
check("data survives reopening the file", k.title == "Kept" and k.status == "published" and k.rules == {"gaze": False}
      and len(k.questions) == 2 and k.questions[0].options == ["3", "4", "5"])
check("schema version set", t._db.execute("PRAGMA user_version").fetchone()[0] == 3)
t.disconnect()
raw = sqlite3.connect(path2)
raw.execute("PRAGMA user_version = 99")
raw.commit(); raw.close()
check("a newer database is refused, not damaged", "newer version" in (raises(StoreError, ExamStore, path2) or ""))

# ---- several threads at once
m = ExamStore(os.path.join(tempfile.mkdtemp(), "m.db"))
errors, made = [], []


def worker(n):
    try:
        for i in range(10):
            e_ = m.create_exam(f"T{n}-{i}", 5, Q)
            m.publish(e_.id)
            made.append(e_.id)
            m.list_exams()
            m.log_event("note", e_.id, "x")
    except Exception as ex:          # noqa: BLE001
        errors.append(repr(ex))


threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
[th.start() for th in threads]
[th.join() for th in threads]
check("threads: no errors", not errors, errors[:2])
check("threads: 60 distinct exams", len(set(made)) == 60 and len(m.list_exams()) == 60)
check("threads: audit chain still intact", m.verify_audit()[0])

print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
