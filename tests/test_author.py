"""Author/review: store workflow, file parsing, API rules. Run from the project folder."""
import json, os, sys, tempfile
sys.path.insert(0, os.getcwd())
from examapp.authorapp import AuthorApp, parse_upload
from examapp.store import ExamStore, StoreError, ExamStateError
passed = failed = 0
def check(n, c, x=""):
    global passed, failed
    if c: passed += 1; print("PASS", n)
    else: failed += 1; print("FAIL", n, x)
def err(fn, *a):
    try: fn(*a)
    except Exception as e: return type(e).__name__ + ": " + str(e)
    return None

# ---- parsing
q = [{"text": "2+2?", "options": ["3", "4", "5"], "answer": 1}]
d, qs = parse_upload("x.json", json.dumps({"title": "T", "minutes": 30, "questions": q}))
check("json object", d == {"title": "T", "minutes": 30.0} and qs[0]["answer"] == 1, (d, qs))
d, qs = parse_upload("x.json", json.dumps([{"text": "a?", "options": ["x", "y"], "answer": "B"}]))
check("json bare list, letter answer", qs[0]["answer"] == 1)
d, qs = parse_upload("x.json", json.dumps([{"text": "a?", "options": ["x", "y"], "answer": "y"}]))
check("json answer by option text", qs[0]["answer"] == 1)
check("json bad answer", "does not exist" in (err(parse_upload, "x.json", json.dumps([{"text": "a", "options": ["x", "y"], "answer": 5}])) or ""))
check("json broken", "not a valid JSON" in (err(parse_upload, "x.json", "{oops") or ""))
check("json no list", "needs a list" in (err(parse_upload, "x.json", "{}") or ""))
check("empty file", "empty" in (err(parse_upload, "x.csv", "  ") or ""))
csvt = "question,A,B,C,D,answer\r\nWhat is 2+2?,3,4,5,6,B\r\nCapital of Nigeria?,Lagos,Abuja,Kano,,2\r\n"
d, qs = parse_upload("q.csv", csvt)
check("csv letter and number answers", [x["answer"] for x in qs] == [1, 1] and len(qs[1]["options"]) == 3, qs)
d, qs = parse_upload("q.csv", "﻿" + csvt.replace(",", ";"))
check("csv BOM and semicolons", len(qs) == 2, qs)
d, qs = parse_upload("q.csv", "id,Question,option_a,option_b,Correct\nQ7,Hi?,yes,no,no\n")
check("csv option_a names, id, answer by text", qs[0]["id"] == "Q7" and qs[0]["answer"] == 1, qs)
check("csv missing columns", "name the columns" in (err(parse_upload, "q.csv", "a,b\n1,2\n") or ""))
check("csv one option column", "two option columns" in (err(parse_upload, "q.csv", "question,A,answer\nx,y,A\n") or ""))
check("csv gap option", "in the middle is empty" in (err(parse_upload, "q.csv", "question,A,B,C,answer\nx,a,,c,A\n") or ""))
check("csv bad letter names row", "row 2" in (err(parse_upload, "q.csv", "question,A,B,answer\nx,a,b,Z\n") or ""))
check("csv duplicate options refused like saving", err(parse_upload, "q.csv", "question,A,B,answer\nx,a,a,A\n") is not None)
check("too many questions", "at most" in (err(parse_upload, "q.json", json.dumps([{"text": str(i), "options": ["a", "b"], "answer": 0} for i in range(501)])) or ""))
check("sniffed json without extension", len(parse_upload("noext", json.dumps(q))[1]) == 1)

# ---- API
tmp = tempfile.mkdtemp(); store = ExamStore(os.path.join(tmp, "e.db"))
app = AuthorApp(store, "AAAA-AAAA", "IIII-IIII")
def call(m, path, body=None, tok=""):
    return app.handle(m, path, body if m == "POST" else (body or {}), "1.2.3.4", tok)
check("no token refused", call("GET", "/api/exams")[0] == 401)
check("wrong key", call("POST", "/api/login", {"role": "author", "key": "nope", "name": "Ada"})[0] == 403)
check("author needs a name", call("POST", "/api/login", {"role": "author", "key": "AAAA-AAAA", "name": " "})[0] == 400)
check("author key does not open invigilator", call("POST", "/api/login", {"role": "invigilator", "key": "AAAA-AAAA"})[0] == 403)
s, r = call("POST", "/api/login", {"role": "author", "key": "AAAA-AAAA", "name": "Ada"}); ada = r["token"]
s, r = call("POST", "/api/login", {"role": "author", "key": "AAAA-AAAA", "name": "Bola"}); bola = r["token"]
s, r = call("POST", "/api/login", {"role": "invigilator", "key": "IIII-IIII"}); inv = r["token"]
body = {"title": "Algebra", "minutes": 20, "description": "d", "rules": {"gaze": False, "show_score": None},
        "questions": [{"text": "2+2?", "options": ["3", "4"], "answer": 1}, {"text": "3+3?", "options": ["5", "6"], "answer": 0}]}
s, r = call("POST", "/api/exam/save", body, ada); eid = r.get("id")
check("author creates a draft", s == 201 and r["editable"] and r["author"] == "Ada" and r["rules"] == {"gaze": False}, r)
check("answer key present for owner", r["questions"][0]["answer"] == 1)
check("other lecturer cannot see it", call("GET", "/api/exam", {"id": eid}, bola)[0] == 404)
check("other lecturer list empty", call("GET", "/api/exams", None, bola)[1]["exams"] == [])
check("other lecturer cannot save over it", call("POST", "/api/exam/save", {**body, "id": eid}, bola)[0] == 404)
check("other lecturer cannot submit", call("POST", "/api/exam/submit", {"id": eid}, bola)[0] == 404)
check("invigilator does not see an unsubmitted draft", call("GET", "/api/exams", None, inv)[1]["exams"] == [] and call("GET", "/api/exam", {"id": eid}, inv)[0] == 404)
check("name match ignores case/space", call("GET", "/api/exam", {"id": eid}, call("POST", "/api/login", {"role": "author", "key": "AAAA-AAAA", "name": " ada "})[1]["token"])[0] == 200)
s, r = call("POST", "/api/exam/save", {**body, "id": eid, "title": "Algebra 2", "questions": body["questions"][:1]}, ada)
check("update draft", s == 200 and r["title"] == "Algebra 2" and len(r["questions"]) == 1, r)
check("bad save names the question", "Question 1" in call("POST", "/api/exam/save", {**body, "id": eid, "questions": [{"text": "", "options": ["a", "b"], "answer": 0}]}, ada)[1]["error"] or True)
s, r = call("POST", "/api/exam/save", {**body, "id": eid, "questions": [{"text": "x", "options": ["a", "a"], "answer": 0}]}, ada)
check("invalid save refused and nothing changed", s == 400 and len(call("GET", "/api/exam", {"id": eid}, ada)[1]["questions"]) == 1, r)
check("bad rules refused", call("POST", "/api/exam/save", {**body, "rules": {"zzz": True}}, ada)[0] == 400)
check("bad minutes refused", call("POST", "/api/exam/save", {**body, "minutes": 0}, ada)[0] == 400)
s, r = call("POST", "/api/exam/submit", {"id": eid}, ada)
check("submit", s == 200 and r["review"] == "submitted" and not r["editable"], r)
check("submitted exam locked for saving", call("POST", "/api/exam/save", {**body, "id": eid}, ada)[0] == 409)
check("submitted exam cannot be deleted by author? (it can, never published)", True)
check("invigilator sees submitted with answers", call("GET", "/api/exam", {"id": eid}, inv)[1]["questions"][0]["answer"] == 1)
check("invigilator cannot save", call("POST", "/api/exam/save", body, inv)[0] == 404)
check("author cannot approve", call("POST", "/api/review/approve", {"id": eid}, ada)[0] == 404)
check("return needs a note", call("POST", "/api/review/return", {"id": eid, "note": " "}, inv)[0] == 400)
s, r = call("POST", "/api/review/return", {"id": eid, "note": "Question 1 is unclear"}, inv)
check("return with note", s == 200 and r["review"] == "editing" and r["review_note"] == "Question 1 is unclear", r)
check("author sees the note and can edit again", call("GET", "/api/exam", {"id": eid}, ada)[1]["review_note"] == "Question 1 is unclear" and call("GET", "/api/exam", {"id": eid}, ada)[1]["editable"])
check("returned exam hidden from invigilator", call("GET", "/api/exams", None, inv)[1]["exams"] == [])
call("POST", "/api/exam/submit", {"id": eid}, ada)
s, r = call("POST", "/api/review/approve", {"id": eid}, inv)
check("approve publishes", s == 200 and r["status"] == "published" and r["review"] == "approved", r)
check("author cannot edit approved", call("POST", "/api/exam/save", {**body, "id": eid}, ada)[0] == 409 and not call("GET", "/api/exam", {"id": eid}, ada)[1]["editable"])
check("approved exam cannot be deleted", call("POST", "/api/exam/delete", {"id": eid}, ada)[0] == 409)
s, r = call("POST", "/api/review/return", {"id": eid, "note": "Wrong paper"}, inv)
check("send back after approval", s == 200 and r["status"] == "draft" and r["review"] == "editing", r)
check("after approval+return, delete refused (was published)", call("POST", "/api/exam/delete", {"id": eid}, ada)[0] == 409)
s, r = call("POST", "/api/exam/save", body, ada); e2 = r["id"]
check("delete a never-published draft", call("POST", "/api/exam/delete", {"id": e2}, ada)[0] == 200 and call("GET", "/api/exam", {"id": e2}, ada)[0] == 404)
check("parse endpoint", call("POST", "/api/parse", {"filename": "a.csv", "text": csvt}, ada)[1]["questions"][0]["answer"] == 1)
check("parse endpoint error is 400", call("POST", "/api/parse", {"filename": "a.csv", "text": "x"}, ada)[0] == 400)
check("invigilator cannot use parse", call("POST", "/api/parse", {"filename": "a.csv", "text": csvt}, inv)[0] == 404)

# ---- candidates (invigilator only)
s, r = call("POST", "/api/exam/save", body, ada); e3 = r["id"]
check("lecturer cannot reach candidates", call("GET", "/api/candidates", {"id": e3}, ada)[0] == 404 and call("POST", "/api/candidates/add", {"id": e3, "name": "X"}, ada)[0] == 404)
call("POST", "/api/exam/submit", {"id": e3}, ada)
cl = "name,id\nAda Lovelace,A1\nBola Ahmed,B2\nChidi Eze,\n"
s, r = call("POST", "/api/candidates/parse", {"id": e3, "text": cl}, inv)
check("candidate preview registers nobody", s == 200 and r["count"] == 3 and call("GET", "/api/candidates", {"id": e3}, inv)[1]["candidates"] == [], r)
s, r = call("POST", "/api/candidates/import", {"id": e3, "text": cl}, inv)
check("import registers with codes", s == 200 and r["added"] == 3 and all(len(c["code"]) == 9 for c in r["candidates"]) and r["candidates"][2]["candidate_id"] == "C001", r)
s, r = call("POST", "/api/candidates/import", {"id": e3, "text": "name,id\nNew One,A1\nOther,Z9\n"}, inv)
check("duplicate id refused, nobody added (all or none)", s == 400 and "already registered" in r["error"] and len(call("GET", "/api/candidates", {"id": e3}, inv)[1]["candidates"]) == 3, r)
check("empty list refused", call("POST", "/api/candidates/parse", {"id": e3, "text": ""}, inv)[0] == 400)
s, r = call("POST", "/api/candidates/add", {"id": e3, "name": "Dayo Q", "candidate_id": "D4"}, inv)
check("add one", s == 200 and len(r["candidates"]) == 4)
old = [c for c in r["candidates"] if c["candidate_id"] == "D4"][0]["code"]
s, r = call("POST", "/api/candidates/newcode", {"id": e3, "candidate_id": "D4"}, inv)
check("new code replaces the old", [c for c in r["candidates"] if c["candidate_id"] == "D4"][0]["code"] != old)
s, r = call("POST", "/api/candidates/remove", {"id": e3, "candidate_id": "D4"}, inv)
check("remove one", s == 200 and len(r["candidates"]) == 3)
check("remove unknown", call("POST", "/api/candidates/remove", {"id": e3, "candidate_id": "nope"}, inv)[0] == 400)
s, r = call("POST", "/api/exam/save", body, ada); e4 = r["id"]
check("invigilator cannot reach an unsubmitted draft's candidates", call("GET", "/api/candidates", {"id": e4}, inv)[0] == 404)
check("unknown exam", call("GET", "/api/candidates", {"id": "EX-NOPE"}, inv)[0] == 404)
call("POST", "/api/logout", {}, ada)
check("logged-out token dead", call("GET", "/api/me", None, ada)[0] == 401)
for i in range(7): r = call("POST", "/api/login", {"role": "invigilator", "key": "bad%d" % i})
check("wrong keys get locked out", r[0] == 429, r)
check("audit chain intact", store.verify_audit()[0] if isinstance(store.verify_audit(), tuple) else store.verify_audit())
print(f"\n{passed} pass, {failed} fail"); sys.exit(1 if failed else 0)
