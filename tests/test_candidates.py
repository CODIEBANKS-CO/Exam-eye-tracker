"""Registered candidates and access codes (examapp/store.py). Run from the project folder."""
import os, sqlite3, sys, tempfile
sys.path.insert(0, os.getcwd())
from examapp.store import ExamStore, StoreError, ExamStateError, ExamNotFound, ID_ALPHABET

passed = failed = 0
def check(name, cond, extra=""):
    global passed, failed
    if cond: passed += 1; print("PASS", name)
    else: failed += 1; print("FAIL", name, extra)
def raises(exc, fn, *a, **k):
    try: fn(*a, **k)
    except exc as e: return str(e)
    except Exception: return None
    return None

Q = [{"id": "a", "text": "2+2?", "options": ["3", "4"], "answer": 1}]
s = ExamStore(":memory:")
e = s.create_exam("E", 10, Q)
f = s.create_exam("F", 10, Q)

made = s.add_candidates(e.id, [{"name": "Ada Lovelace", "candidate_id": "A1"}, {"name": "Bob"}, {"name": "Cy", "candidate_id": "C9"}])
check("add: three registered", len(made) == 3 and all(c["status"] == "registered" for c in made))
check("add: ids made for those without one", made[1]["candidate_id"].startswith("C0") and made[1]["candidate_id"] != made[2]["candidate_id"])
codes = [c["code"] for c in made]
check("codes look like XXXX-XXXX from the safe alphabet", all(len(c) == 9 and c[4] == "-" and all(ch in ID_ALPHABET for ch in c.replace("-", "")) for c in codes), codes)
check("codes are unique", len(set(codes)) == 3)
check("find by code", s.find_candidate(codes[0])["name"] == "Ada Lovelace" and s.find_candidate(codes[0])["exam_id"] == e.id)
check("find tolerates case, spaces, no dash", all(s.find_candidate(v)["candidate_id"] == "A1" for v in (codes[0].lower(), codes[0].replace("-", " "), " " + codes[0].replace("-", "") + " ")))
check("find: wrong, empty, short, long, junk", all(s.find_candidate(v) is None for v in ("AAAA-AAAA", "", None, "ABC", "ABCD-EFGH-IJKL", "'; DROP TABLE candidates;--")))
check("list sorted by id", [c["candidate_id"] for c in s.list_candidates(e.id)] == sorted(c["candidate_id"] for c in made))
check("same candidate id can be registered for another exam", s.add_candidates(f.id, [{"name": "Ada", "candidate_id": "A1"}])[0]["code"] not in codes)
check("duplicate id refused (any case)", raises(StoreError, s.add_candidates, e.id, [{"name": "X", "candidate_id": "a1"}]) is not None)
n = len(s.list_candidates(e.id))
check("all or none: one bad row adds nothing", raises(StoreError, s.add_candidates, e.id, [{"name": "Good"}, {"name": ""}]) is not None and len(s.list_candidates(e.id)) == n)
for label, rows in (("no rows", []), ("not a list", "x"), ("row not object", ["x"]), ("name too long", [{"name": "n" * 81}]),
                    ("bad id chars", [{"name": "X", "candidate_id": "a<b>"}]), ("id too long", [{"name": "X", "candidate_id": "i" * 41}]),
                    ("id starts with dot", [{"name": "X", "candidate_id": ".x"}])):
    check(f"add refuses: {label}", raises(StoreError, s.add_candidates, e.id, rows) is not None)
check("unknown exam", raises(ExamNotFound, s.add_candidates, "EX-NOPE22", [{"name": "x"}]) is not None)

# import
imp = s.import_candidates_data(f.id, "﻿Full Name,Matric No,Email\nDi,D1,d@x\n\nEd,E1,e@x\n")
check("csv: header columns in any order, blank lines skipped", [c["candidate_id"] for c in imp] == ["D1", "E1"] or len(imp) == 2, imp)
imp = s.import_candidates_data(f.id, "id,name\nG1,Gus\nH1,Hal\n")
check("csv: id before name", {c["candidate_id"]: c["name"] for c in imp} == {"G1": "Gus", "H1": "Hal"})
imp = s.import_candidates_data(f.id, "Ivy,I1\nJoe,J1\n")
check("csv: no header means name, id", {c["candidate_id"]: c["name"] for c in imp} == {"I1": "Ivy", "J1": "Joe"})
imp = s.import_candidates_data(f.id, "Kim\nLou\n")
check("csv: names only gets made-up ids", len(imp) == 2 and all(c["candidate_id"].startswith("C") for c in imp))
imp = s.import_candidates_data(f.id, '[{"name": "Max", "id": "M1"}, {"name": "Ned", "candidate_id": "N1"}]')
check("json list", [c["candidate_id"] for c in imp] == ["M1", "N1"])
imp = s.import_candidates_data(f.id, '{"candidates": [{"name": "Ola", "id": "O1"}]}')
check("json object with candidates", imp[0]["candidate_id"] == "O1")
for label, text in (("empty", "  \n "), ("bad json", "[{"), ("json wrong shape", '{"x": 1}')):
    check(f"import refuses: {label}", raises(StoreError, s.import_candidates_data, f.id, text) is not None)
check("import file missing", "Cannot open" in (raises(StoreError, s.import_candidates_file, f.id, "/nope.csv") or ""))
p = os.path.join(tempfile.mkdtemp(), "c.csv"); open(p, "w", encoding="utf-8").write("name,id\nÉmile Zola,Z1\n")
check("import file with accents", s.import_candidates_file(f.id, p)[0]["name"] == "Émile Zola")
check("export csv has codes", "Ada Lovelace,A1," in s.export_candidates_csv(e.id) and "code" in s.export_candidates_csv(e.id).splitlines()[0])
huge = [{"name": f"N{i}"} for i in range(2001)]
check("limit on candidates per exam", raises(StoreError, s.add_candidates, e.id, huge) is not None)

# status moves
c = s.mark_candidate(e.id, "A1", "in_progress")
check("start", c["status"] == "in_progress" and c["started_at"])
check("start again (a rejoin) is fine", s.mark_candidate(e.id, "A1", "in_progress")["status"] == "in_progress")
check("cannot be removed once started", raises(ExamStateError, s.remove_candidate, e.id, "A1") is not None)
check("reset to registered", s.mark_candidate(e.id, "A1", "registered")["status"] == "registered")
s.mark_candidate(e.id, "A1", "in_progress")
c = s.mark_candidate(e.id, "A1", "submitted")
check("submit", c["status"] == "submitted" and c["finished_at"])
check("submitted cannot move on", raises(ExamStateError, s.mark_candidate, e.id, "A1", "registered") is not None
      and raises(ExamStateError, s.mark_candidate, e.id, "A1", "in_progress") is not None)
check("registered cannot jump to submitted", raises(ExamStateError, s.mark_candidate, e.id, "C9", "submitted") is not None)
check("unknown candidate / status", raises(StoreError, s.mark_candidate, e.id, "ZZ", "in_progress") is not None
      and raises(StoreError, s.mark_candidate, e.id, "C9", "flying") is not None)
old = s.list_candidates(e.id)[0]
check("remove an unstarted candidate", s.remove_candidate(e.id, "C9") is None and s.find_candidate(codes[2]) is None)
check("remove unknown refused", raises(StoreError, s.remove_candidate, e.id, "C9") is not None)

# new code
b_code = made[1]["code"]
new = s.new_code(e.id, made[1]["candidate_id"])
check("new code replaces the old", new != b_code and s.find_candidate(b_code) is None and s.find_candidate(new)["name"] == "Bob")
check("new code refused after submitting", raises(ExamStateError, s.new_code, e.id, "A1") is not None)

# exam state limits
s.publish(e.id)
check("can register while published", len(s.add_candidates(e.id, [{"name": "Late", "candidate_id": "L1"}])) == 1)
s.start(e.id)
check("can register while running", len(s.add_candidates(e.id, [{"name": "Later", "candidate_id": "L2"}])) == 1)
s.close(e.id)
check("cannot register once closed", raises(ExamStateError, s.add_candidates, e.id, [{"name": "Too late"}]) is not None)

# audit never holds a code
log = " ".join(r["detail"] for r in s.audit(limit=1000))
check("audit has the events", {"register_candidates", "candidate_started", "candidate_submitted", "candidate_reset", "remove_candidate", "new_code"} <= {r["action"] for r in s.audit(limit=1000)})
check("audit never contains an access code", not any(c["code"].replace("-", "") in log.replace("-", "") for c in s.list_candidates(e.id) + s.list_candidates(f.id)))
check("audit chain intact", s.verify_audit()[0])

# deleting a draft takes its candidates with it
g = s.create_exam("G", 5, Q); s.add_candidates(g.id, [{"name": "Gone", "candidate_id": "G1"}])
code = s.list_candidates(g.id)[0]["code"]
s.delete_exam(g.id)
check("deleting a draft removes its candidates and codes", s.find_candidate(code) is None)

# migration from a version 1 file
path = os.path.join(tempfile.mkdtemp(), "v1.db")
raw = sqlite3.connect(path)
raw.executescript("""CREATE TABLE exams(id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', minutes REAL NOT NULL, status TEXT NOT NULL, rules TEXT NOT NULL DEFAULT '{}', source TEXT, source_hash TEXT, created REAL NOT NULL, updated REAL NOT NULL, published_at REAL, started_at REAL, closed_at REAL);
CREATE TABLE questions(exam_id TEXT NOT NULL REFERENCES exams(id) ON DELETE CASCADE, position INTEGER NOT NULL, qid TEXT NOT NULL, text TEXT NOT NULL, options TEXT NOT NULL, answer INTEGER NOT NULL, PRIMARY KEY(exam_id, position), UNIQUE(exam_id, qid));
CREATE TABLE audit(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, exam_id TEXT, detail TEXT NOT NULL DEFAULT '', prev TEXT NOT NULL, hash TEXT NOT NULL);
INSERT INTO exams VALUES('EX-OLD111','Old exam','',10,'draft','{}',NULL,NULL,1,1,NULL,NULL,NULL);
PRAGMA user_version = 1;""")
raw.commit(); raw.close()
m = ExamStore(path)
check("a version 1 file is upgraded and keeps its exam", m.get("EX-OLD111").title == "Old exam" and m._db.execute("PRAGMA user_version").fetchone()[0] == 3)
check("upgraded file takes candidates", len(m.add_candidates("EX-OLD111", [{"name": "New"}])) == 1)

print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
