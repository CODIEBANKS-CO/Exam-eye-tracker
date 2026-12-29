"""
The author and review side of the exam: outside exam time, a lecturer writes (or uploads) the questions in a web page and
submits them; the invigilator reviews the submitted exam and approves it (it is then published, locked and ready) or sends
it back with a note. Nothing here touches a camera or a candidate: it only works on the exam records (examapp/store.py).

Two people, two keys (made fresh each time test_quest.py starts):
  * the lecturer signs in with the author key and a name; they see and change only the exams they wrote, while those are
    drafts that have not been submitted;
  * the invigilator signs in with the invigilator key; they see the exams that were submitted (with the answer key) and
    can approve or send back, but cannot change a question.

The answer key is only ever sent to a signed-in lecturer (their own exams) or the invigilator.
"""

import csv
import io
import json
import mimetypes
import os
import re
import secrets
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

from facelib import config as cfg
from .auth import AdminAuth
from .engine import QuestionError
from .server import QuietServer, STATIC_DIR, _lan_names
from .store import (ExamNotFound, ExamStateError, StoreError, clean_minutes, clean_questions, clean_rules,
                    clean_title, MAX_QUESTIONS, RULE_NAMES)

MAX_SESSIONS = 200
MAX_NAME = 60
LETTERS = "ABCDEFGH"


# --------------------------------------------------------------------------- reading uploaded question files
def _answer_index(value, options, where, csv_style):
    """The number (0-based) of the right option from a letter (B), a number or the option's own text."""
    if isinstance(value, bool):
        raise StoreError(f"{where}: the answer is not valid")
    if isinstance(value, int):
        index = value - 1 if csv_style else value
    else:
        text = str(value if value is not None else "").strip()
        if not text:
            raise StoreError(f"{where}: no answer is given")
        if len(text) == 1 and text.upper() in LETTERS[:len(options)]:
            index = LETTERS.index(text.upper())
        elif text.isdigit():
            index = int(text) - 1 if csv_style else int(text)
        else:
            matches = [i for i, o in enumerate(options) if o.strip().lower() == text.lower()]
            if len(matches) != 1:
                raise StoreError(f"{where}: the answer {text!r} is not a letter, a number or one of the options")
            index = matches[0]
    if not 0 <= index < len(options):
        raise StoreError(f"{where}: the answer points to an option that does not exist")
    return index


def _parse_json(text):
    try:
        data = json.loads(text)
    except ValueError as e:
        raise StoreError(f"This is not a valid JSON file ({e}).") from None
    meta = {}
    if isinstance(data, dict):
        meta = {k: data[k] for k in ("title", "description", "minutes", "rules") if k in data}
        items = data.get("questions")
    else:
        items = data
    if not isinstance(items, list) or not items:
        raise StoreError('The JSON file needs a list of questions: {"questions": [{"text": ..., "options": [...], "answer": 0}]}.')
    out = []
    for n, item in enumerate(items, 1):
        where = f"question {n}"
        if not isinstance(item, dict):
            raise StoreError(f"{where}: must be an object with text, options and answer")
        options = item.get("options")
        if not isinstance(options, list) or not all(isinstance(o, str) for o in options):
            raise StoreError(f"{where}: \"options\" must be a list of texts")
        q = {"text": item.get("text"), "options": [o.strip() for o in options],
             "answer": _answer_index(item.get("answer"), options, where, csv_style=False)}
        if isinstance(item.get("id"), str) and item["id"].strip():
            q["id"] = item["id"].strip()
        out.append(q)
    return meta, out


_OPTION_HEADER = re.compile(r"^(?:option|choice|answer)?\s*[_\-. ]?\s*([a-h]|[1-8])$", re.I)


def _parse_csv(text):
    text = text.lstrip("﻿")
    sample = text[:2000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise StoreError("The CSV file needs a header row and at least one question row.")
    header = [h.strip().lower() for h in rows[0]]
    def find(names):
        for i, h in enumerate(header):
            if h in names:
                return i
        return None
    qcol = find({"question", "text", "q", "question text"})
    acol = find({"answer", "correct", "key", "correct answer", "right answer"})
    icol = find({"id", "qid", "number", "no"})
    if qcol is None or acol is None:
        raise StoreError("The first row of the CSV must name the columns: question, the options (A, B, C, D or option_a, option_b ...) and answer.")
    ocols = [i for i, h in enumerate(header) if i not in (qcol, acol, icol) and _OPTION_HEADER.match(h)]
    if len(ocols) < 2:
        raise StoreError("The CSV needs at least two option columns, named A, B, C, D (or option_a, option_b ...).")
    out = []
    for n, row in enumerate(rows[1:], 2):
        where = f"row {n}"
        cell = lambda i: row[i].strip() if i is not None and i < len(row) else ""
        options = [cell(i) for i in ocols]
        while options and not options[-1]:
            options.pop()
        if any(not o for o in options):
            raise StoreError(f"{where}: an option in the middle is empty (empty options are only allowed at the end)")
        q = {"text": cell(qcol), "options": options, "answer": _answer_index(cell(acol), options, where, csv_style=True)}
        if cell(icol):
            q["id"] = cell(icol)
        out.append(q)
    return {}, out


def parse_upload(filename, text):
    """Read an uploaded question file (JSON or CSV). Returns (details, [question dicts]); raises StoreError with a plain message.
    The questions are checked the same way as when they are saved."""
    if not isinstance(text, str) or not text.strip():
        raise StoreError("The file is empty.")
    name = str(filename or "").lower()
    stripped = text.lstrip("﻿").lstrip()
    is_json = name.endswith(".json") or (not name.endswith(".csv") and stripped[:1] in "[{")
    meta, questions = _parse_json(text.lstrip("﻿")) if is_json else _parse_csv(text)
    if len(questions) > MAX_QUESTIONS:
        raise StoreError(f"An exam can have at most {MAX_QUESTIONS} questions; this file has {len(questions)}.")
    clean_questions(questions)               # same checks as saving: raises StoreError naming the question
    details = {}
    if isinstance(meta.get("title"), str) and meta["title"].strip():
        details["title"] = meta["title"].strip()[:120]
    if isinstance(meta.get("description"), str):
        details["description"] = meta["description"].strip()[:2000]
    if isinstance(meta.get("minutes"), (int, float)) and not isinstance(meta["minutes"], bool) and 0 < meta["minutes"] <= 600:
        details["minutes"] = float(meta["minutes"])
    if isinstance(meta.get("rules"), dict):
        try:
            details["rules"] = clean_rules(meta["rules"])
        except StoreError:
            pass
    return details, questions


# --------------------------------------------------------------------------- the application
class AuthorApp:
    """What the author page talks to. `handle(method, path, params, ip, token)` returns (status, payload)."""

    def __init__(self, store, author_key=None, invigilator_key=None):
        self.store = store
        self.author_auth = AdminAuth(author_key)
        self.invigilator_auth = AdminAuth(invigilator_key)
        self._sessions = OrderedDict()           # token -> (role, name)
        self._lock = threading.Lock()

    @property
    def author_key(self):
        return self.author_auth.key

    @property
    def invigilator_key(self):
        return self.invigilator_auth.key

    # ------------------------------------------------------------------ sessions
    def _login(self, body):
        role, key = str(body.get("role", "")), str(body.get("key", ""))
        if role not in ("author", "invigilator"):
            return 400, {"error": "Choose lecturer or invigilator."}
        name = " ".join(str(body.get("name", "")).split())[:MAX_NAME]
        if role == "author" and not name:
            return 400, {"error": "Type your name, so your exams are listed under it."}
        auth = self.author_auth if role == "author" else self.invigilator_auth
        result, value = auth.login(key)
        if result == "locked":
            return 429, {"error": f"Too many wrong keys. Wait {int(value) + 1} seconds.", "retry_seconds": int(value) + 1}
        if result != "ok":
            return 403, {"error": "That key is not right."}
        with self._lock:
            self._sessions[value] = (role, name if role == "author" else "invigilator")
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.popitem(last=False)
        return 200, {"token": value, "role": role, "name": self._sessions[value][1]}

    def _session(self, token):
        with self._lock:
            found = self._sessions.get(str(token or ""))
        if found is None:
            return None
        auth = self.author_auth if found[0] == "author" else self.invigilator_auth
        return found if auth.valid(token) else None

    # ------------------------------------------------------------------ visibility
    @staticmethod
    def _mine(exam, name):
        return exam.author.strip().lower() == name.strip().lower() and bool(exam.author)

    def _visible(self, exam, role, name):
        if role == "author":
            return self._mine(exam, name)
        return not (exam.status == "draft" and exam.review == "editing")        # the invigilator sees what was submitted

    def _exam_dict(self, exam, role):
        return {"id": exam.id, "title": exam.title, "description": exam.description, "minutes": exam.minutes,
                "status": exam.status, "review": exam.review, "review_note": exam.review_note, "author": exam.author,
                "rules": exam.rules, "created": exam.created, "updated": exam.updated, "submitted_at": exam.submitted_at,
                "published_at": exam.published_at,
                "editable": exam.status == "draft" and exam.review == "editing" and role == "author",
                "questions": [{"id": q.id, "text": q.text, "options": list(q.options), "answer": q.answer} for q in exam.questions]}

    def _owned(self, exam_id, role, name):
        exam = self.store.get(exam_id)
        if not self._visible(exam, role, name):
            raise ExamNotFound(f"There is no exam {exam_id!r} for you.")
        return exam

    # ------------------------------------------------------------------ requests
    def handle(self, method, path, params, ip="", token=""):
        try:
            if method == "POST" and path == "/api/login":
                return self._login(params)
            session = self._session(token)
            if session is None:
                return 401, {"error": "Please sign in again."}
            role, name = session
            if method == "POST" and path == "/api/logout":
                with self._lock:
                    self._sessions.pop(str(token), None)
                return 200, {"ok": True}
            if method == "GET" and path == "/api/me":
                return 200, {"role": role, "name": name, "rule_names": sorted(RULE_NAMES)}
            if method == "GET" and path == "/api/exams":
                rows = []
                for r in self.store.list_exams():
                    exam = self.store.get(r["id"])
                    if self._visible(exam, role, name):
                        rows.append({**r, "review_note": exam.review_note, "submitted_at": exam.submitted_at,
                                     "editable": exam.status == "draft" and exam.review == "editing" and role == "author"})
                return 200, {"exams": rows}
            if method == "GET" and path == "/api/exam":
                return 200, self._exam_dict(self._owned(str(params.get("id", "")), role, name), role)
            if path.startswith("/api/candidates"):
                if role != "invigilator":
                    return 404, {"error": "Unknown request"}
                return self._candidates(method, path, params)
            if role == "author":
                return self._author(method, path, params, name)
            return self._invigilator(method, path, params)
        except ExamNotFound as e:
            return 404, {"error": str(e)}
        except ExamStateError as e:
            return 409, {"error": str(e)}
        except (StoreError, QuestionError) as e:
            return 400, {"error": str(e)}

    def _author(self, method, path, p, name):
        actor = f"author:{name}"
        if method != "POST":
            return 404, {"error": "Unknown request"}
        if path == "/api/parse":
            details, questions = parse_upload(p.get("filename"), p.get("text"))
            return 200, {"details": details, "questions": questions}
        if path == "/api/exam/save":
            return self._save(p, name, actor)
        if path == "/api/exam/submit":
            exam = self._owned(str(p.get("id", "")), "author", name)
            return 200, self._exam_dict(self.store.submit_for_review(exam.id, actor), "author")
        if path == "/api/exam/delete":
            exam = self._owned(str(p.get("id", "")), "author", name)
            self.store.delete_exam(exam.id, actor)
            return 200, {"ok": True}
        return 404, {"error": "Unknown request"}

    def _save(self, p, name, actor):
        """Create or update an exam with its details and its questions. Everything is checked before anything is written."""
        title = clean_title(p.get("title"))
        minutes = clean_minutes(p.get("minutes"))
        rules = p.get("rules") if isinstance(p.get("rules"), dict) else {}
        clean_rules({k: v for k, v in rules.items()})
        description = str(p.get("description") or "")
        questions = p.get("questions") if isinstance(p.get("questions"), list) else []
        clean_questions(questions)
        exam_id = str(p.get("id") or "").strip()
        if not exam_id:
            exam = self.store.create_exam(title, minutes, questions, rules, description, actor, source="author page", author=name)
            return 201, self._exam_dict(exam, "author")
        exam = self._owned(exam_id, "author", name)
        self.store.update_exam(exam.id, title, minutes, rules, description, actor)
        exam = self.store.set_questions(exam.id, questions, actor)
        return 200, self._exam_dict(exam, "author")

    def _candidates(self, method, path, p):
        """The invigilator's list of registered candidates (name, id and the personal access code) for an exam.
        Only the invigilator ever receives the codes."""
        actor = "invigilator"
        exam = self._owned(str(p.get("id", "")), "invigilator", "")
        def listing():
            return {"exam_id": exam.id, "status": self.store.get(exam.id).status,
                    "candidates": self.store.list_candidates(exam.id)}
        if method == "GET" and path == "/api/candidates":
            return 200, listing()
        if method != "POST":
            return 404, {"error": "Unknown request"}
        if path == "/api/candidates/parse":                # look at a file before registering anyone
            rows = self.store.parse_candidates(p.get("text"))
            return 200, {"candidates": rows, "count": len(rows)}
        if path == "/api/candidates/import":
            made = self.store.import_candidates_data(exam.id, p.get("text"), actor)
            return 200, {**listing(), "added": len(made)}
        if path == "/api/candidates/add":
            made = self.store.add_candidates(exam.id, [{"name": p.get("name"), "candidate_id": p.get("candidate_id")}], actor)
            return 200, {**listing(), "added": len(made)}
        if path == "/api/candidates/remove":
            self.store.remove_candidate(exam.id, str(p.get("candidate_id", "")), actor)
            return 200, listing()
        if path == "/api/candidates/newcode":
            self.store.new_code(exam.id, str(p.get("candidate_id", "")), actor)
            return 200, listing()
        return 404, {"error": "Unknown request"}

    def _invigilator(self, method, path, p):
        actor = "invigilator"
        if method != "POST":
            return 404, {"error": "Unknown request"}
        exam = self._owned(str(p.get("id", "")), "invigilator", "")
        if path == "/api/review/approve":
            return 200, self._exam_dict(self.store.approve(exam.id, actor, str(p.get("note") or "")), "invigilator")
        if path == "/api/review/return":
            return 200, self._exam_dict(self.store.return_for_changes(exam.id, p.get("note"), actor), "invigilator")
        return 404, {"error": "Unknown request"}


# --------------------------------------------------------------------------- HTTP
def make_handler(app, https):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ExamAuthor"
        protocol_version = "HTTP/1.1"
        timeout = 60

        def setup(self):
            import ssl
            self.bad_tls = False
            if isinstance(self.request, ssl.SSLSocket):
                try:
                    self.request.settimeout(10)
                    self.request.do_handshake()
                    self.request.settimeout(None)
                except (ssl.SSLError, OSError):
                    self.bad_tls = True
            super().setup()

        def handle(self):
            if not self.bad_tls:
                super().handle()

        def log_message(self, *args):
            pass

        def _send(self, status, payload, ctype="application/json", raw=None, download=None):
            data = raw if raw is not None else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _refuse(self, status, payload):
            self.close_connection = True
            return self._send(status, payload)

        def _allowed_host(self):
            import ipaddress
            host = self.headers.get("Host", "")
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            try:
                ipaddress.ip_address(name.strip("[]"))
                return True
            except ValueError:
                return name.lower() in _lan_names() or name.lower().endswith(".local")

        def _allowed_origin(self):
            if not self._allowed_host():
                return False
            origin = self.headers.get("Origin")
            return not origin or origin == f"{'https' if https else 'http'}://{self.headers.get('Host', '')}"

        def _invigilator_only(self, path, body=None):
            """On the listener open to the network (the lecturers') the invigilator's requests are refused."""
            if not self.server.lecturers_only:
                return False
            if path.startswith("/api/candidates") or path.startswith("/api/review/"):
                return True
            return path == "/api/login" and isinstance(body, dict) and body.get("role") == "invigilator"

        def do_GET(self):
            if not self._allowed_host():
                return self._send(403, {"error": "Forbidden"})
            parts = urlsplit(self.path)
            if self._invigilator_only(parts.path):
                return self._send(404, {"error": "Unknown request"})
            if parts.path.startswith("/api/"):
                params = {k: v[0] for k, v in parse_qs(parts.query).items()}
                status, payload = app.handle("GET", parts.path, params, self.client_address[0], self.headers.get("X-Token", ""))
                return self._send(status, payload)
            if parts.path not in ("/", "/index.html", "/author", "/author.html"):
                return self._send(404, {"error": "Not found"})
            with open(os.path.join(STATIC_DIR, "author.html"), "rb") as f:
                self._send(200, None, "text/html; charset=utf-8", f.read())

        def do_POST(self):
            if not self._allowed_origin():
                return self._refuse(403, {"error": "Forbidden"})
            parts = urlsplit(self.path)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > cfg.AUTHOR_MAX_BODY:
                    return self._refuse(413, {"error": "That file is too large."})
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._refuse(400, {"error": "Bad request"})
            if self._invigilator_only(parts.path, body):
                if parts.path == "/api/login":
                    return self._send(403, {"error": "The invigilator signs in on the exam computer itself."})
                return self._send(404, {"error": "Unknown request"})
            status, payload = app.handle("POST", parts.path, body, self.client_address[0], self.headers.get("X-Token", ""))
            self._send(status, payload)
    return Handler


def serve(app, host, port, tls=None, lecturers_only=False):
    """Create the author/review web server (not yet running). `lecturers_only=True` is for the listener open to the
    network: the invigilator's sign-in, review and candidate requests are refused there."""
    server = QuietServer((host, port), make_handler(app, bool(tls)))
    server.lecturers_only = lecturers_only
    if tls:
        from .tls import server_context
        server.socket = server_context(*tls).wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        server.https = True
    return server
