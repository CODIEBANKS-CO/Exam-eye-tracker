"""
The exam server: a small local web server (Python standard library only) that serves the exam
page and keeps the exam state. The page never receives the answer key, and the clock is the
server's, so changing the page's timer does nothing.

Order of events for a candidate:  start (name, ID, consent)  ->  gaze calibration (the page shows the
dots, the camera monitor collects them)  ->  begin (the clock starts)  ->  questions  ->  submit.

Only one candidate can sit the exam on this computer at a time. A page refresh picks the same
exam up again (the page keeps its token for the browser tab).
"""

import csv
import hmac
import json
import ssl
import sys
import mimetypes
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from facelib import config as cfg
from facelib.events import log_note

from .auth import AdminAuth
from .engine import ExamSession, QuestionError, load_questions  # noqa: F401
from .hub import MAX_FRAME, MAX_PICTURE, Room  # noqa: F401
from .monitor import warning_text
from .store import RULE_NAMES

_SUMMARY_LOCK = threading.Lock()     # several candidates can finish at the same moment (summary.csv is shared)
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
BROWSER_EVENTS = {   # what the page may report -> is it a flag worth keeping in events.csv?
    "LEFT_EXAM_WINDOW": True, "RETURNED_TO_EXAM": False, "FULLSCREEN_EXITED": True,
    "COPY_ATTEMPT": True, "PASTE_ATTEMPT": True, "RIGHT_CLICK": False, "PAGE_RELOADED": False,
}
MAX_BODY = 20_000
MAX_REPORT = 120_000     # a candidate computer's status report (its flags and events) is bigger than a page's request


class ExamApp:
    """Everything the handler needs; separate from HTTP so tests can drive it directly."""

    def __init__(self, monitor, questions_path=None, clock=None, room=None, exam=None, minutes=None):
        """The exam is `exam` (an examapp.store.Exam record) or, when none is given, the question file.
        `minutes` overrides the time allowed for this run only (the --minutes option)."""
        if exam is not None:
            self.title, self.questions = exam.title, list(exam.questions)
            self.exam_id, self.rules = exam.id, dict(exam.rules)
            self._minutes = minutes if minutes else exam.minutes
        else:
            self.title, self.questions = load_questions(questions_path or cfg.EXAM_QUESTIONS_FILE)
            self.exam_id, self.rules = None, {}
            self._minutes = minutes or None            # None: follow EXAM_MINUTES in facelib/config.py
        self.store = None                              # the ExamStore this exam came from (set by the launcher), or None
        self.browser_camera = False                    # True for a browser candidate: the camera is the pictures the page posts
        self.context_prefix = ""                       # names the candidate in the event log when several share one log
        self.on_finish = None                          # called with the result when the sitting ends (set by MultiHost)
        self.monitor = monitor
        self.clock = clock
        self.session = None
        self.result_path = None
        self.lock = threading.RLock()
        self._camera_loss_logged = False
        self.auth = AdminAuth(cfg.EXAM_ADMIN_KEY)     # the invigilator key is made here, once per run
        self.session_number = 0                       # counts candidates registered since the server started
        self.room = room                              # a Room when this computer is the invigilator's hub
        self.room_link = False                        # True when this computer reports to a hub

    # ------------------------------ helpers -------------------------------
    @property
    def minutes(self):
        return cfg.EXAM_MINUTES if self._minutes is None else self._minutes

    def _audit(self, action, detail):
        """Write a line about this exam's sitting to the audit log (never lets a log problem stop the exam)."""
        if self.store is not None and self.exam_id:
            try:
                self.store.log_event(action, self.exam_id, detail, actor="exam-app")
            except Exception as e:          # noqa: BLE001 - the exam goes on; the console shows the note
                log_note("AUDIT_LOG_FAILED", str(e))

    def rule(self, name):
        """An exam rule: the exam record's own setting, or the program's setting when it leaves it open."""
        value = self.rules.get(name)
        return getattr(cfg, RULE_NAMES[name]) if value is None else value

    def _new_session(self, name, candidate_id):
        kw = {} if self.clock is None else {"clock": self.clock}
        s = ExamSession(self.questions, name, candidate_id, minutes=self.minutes, defer_start=True,
                        shuffle_questions=self.rules.get("shuffle_questions"),
                        shuffle_options=self.rules.get("shuffle_options"), **kw)
        if self.exam_id:
            s.exam_meta = {"exam_id": self.exam_id, "exam_title": self.title}
        return s

    def gaze_wanted(self):
        """Gaze calibration is used when switched on and the camera is really running."""
        return bool(self.rule("gaze")) and self.monitor.status["state"] == "running"

    def face_wanted(self):
        """The face check is part of the exam when it is switched on and the camera is really running."""
        check = getattr(self.monitor, "face_available", None)
        return bool(check and check())

    def info(self):
        status = self.monitor.status
        return {"title": self.title, "questions": len(self.questions), "minutes": self.minutes,
                "exam_id": self.exam_id,
                "camera": status, "in_progress": self.session is not None and self.session.finished is None,
                "show_score": bool(self.rule("show_score")), "gaze": self.gaze_wanted(), "face": self.face_wanted(),
                "face_required": bool(self.rule("face_required")),
                "show_gaze": bool(cfg.EXAM_SHOW_GAZE_DOT), "room": bool(self.room_link)}

    def _on_flag(self, name, seconds, detail, snapshot=None):
        with self.lock:
            if self.session is not None and self.session.finished is None:
                self.session.add_event("camera", name, detail, seconds, snapshot)

    def _tag(self, n):
        """'Q5', or 'A123 Q5' when several candidates share one event log."""
        return f"{self.context_prefix} Q{n}".strip() if n else self.context_prefix

    def _context(self):
        s = self.session
        return self._tag(None if s is None else s.current_number)

    def _finish(self, reason):
        s = self.session
        if s.face_match is not None and not s.face_match.get("skipped"):
            s.face_match = {**s.face_match, **(self.monitor.face_summary() or {})}   # final scores and counts
        result = s.submit(reason)
        self.monitor.end_exam()
        if self.result_path is None:
            self.result_path = s.save_result()
            self._append_summary(result)
            self._audit("sitting_finished", f"candidate {s.candidate_id}: {result['finish_reason']}, "
                        f"answered {result['answered']}/{result['out_of']}, {len(result['flags'])} flags, "
                        f"result {os.path.basename(self.result_path)}")
            if self.on_finish is not None:
                try:
                    self.on_finish(result)
                except Exception as e:          # noqa: BLE001 - the candidate's result is saved; the host logs the problem
                    log_note("FINISH_HOOK_FAILED", str(e))
        return result

    def _append_summary(self, result):
        path = os.path.join(cfg.EXAM_RESULTS_DIR, "summary.csv")
        with _SUMMARY_LOCK:
            self._write_summary_row(path, result)

    def _write_summary_row(self, path, result):
        os.makedirs(cfg.EXAM_RESULTS_DIR, exist_ok=True)
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["finished", "candidate", "candidate_id", "score", "out_of", "answered",
                            "finish_reason", "flag_count", "flag_names", "result_file"])
            w.writerow([result["finished"], result["candidate"], result["candidate_id"], result["score"],
                        result["out_of"], result["answered"], result["finish_reason"], len(result["flags"]),
                        " ".join(sorted(result["flag_counts"])), os.path.basename(self.result_path)])

    def _check_time(self):
        """Finish the exam by itself when time is up (whoever asks first triggers it)."""
        s = self.session
        if s is not None and s.finished is None and s.expired:
            self._finish("time up")

    def _check_camera(self):
        s, status = self.session, self.monitor.status
        if s is not None and s.begun and s.finished is None and status["state"] == "error" \
                and not self._camera_loss_logged:
            self._camera_loss_logged = True
            s.add_event("system", "CAMERA_MONITOR_STOPPED", status.get("message", ""))
            log_note("CAMERA_MONITOR_STOPPED", f"{self.context_prefix}: {status.get('message', '')}".lstrip(": "))
        elif s is not None and s.begun and s.finished is None and status["state"] == "running" \
                and self._camera_loss_logged and self.browser_camera:
            self._camera_loss_logged = False          # a browser's pictures can come back; a webcam that failed does not
            s.add_event("system", "CAMERA_RESTORED", "the camera pictures are coming again")
            log_note("CAMERA_RESTORED", self.context_prefix)

    def _auth(self, body):
        s = self.session
        if s is None or not hmac.compare_digest(str(body.get("token", "")), s.token):
            return None
        return s

    def _final_view(self):
        r = self.session.finished
        out = {"finished": True, "reason": r["finish_reason"], "answered": r["answered"],
               "out_of": r["out_of"], "show_score": bool(self.rule("show_score"))}
        if self.rule("show_score"):
            out["score"] = r["score"]
        return out

    # ------------------------------- routes -------------------------------
    def handle(self, method, path, body, ip=""):
        """Return (status, json-able dict). `ip` is the caller's address (used by the many-candidates host)."""
        with self.lock:
            self._check_time()
            self._check_camera()
            if method == "GET" and path == "/api/info":
                return 200, self.info()
            if method == "POST" and path == "/api/start":
                return self._start(body)
            if method == "POST" and path == "/api/admin/login":
                return self._admin_login(body)
            if method == "POST" and path == "/api/admin/logout":
                self.auth.logout(body.get("token"))
                return 200, {"ok": True}
            s = self._auth(body)
            if s is None:
                return 401, {"error": "No exam session for this token. Reload the page."}
            if method == "POST" and path == "/api/state":
                if s.finished is not None:
                    return 200, self._final_view()
                if body.get("w") and body.get("h"):
                    try:
                        self.monitor.set_gaze_view(bool(body.get("fs")), float(body["w"]), float(body["h"]))
                    except (TypeError, ValueError):
                        pass
                warn = ""
                if self.rule("show_warnings") and s.begun:
                    warn = warning_text(self.monitor.status.get("active", []))
                return 200, {"finished": False, "remaining": round(s.remaining(), 1), "warning": warn,
                             "camera": self.monitor.status["state"]}
            if method == "POST" and path == "/api/exam":
                if s.finished is not None:
                    return 200, self._final_view()
                return 200, s.payload()
            if method == "POST" and path == "/api/prepare":
                return 200, self._prepare(s)
            if s.finished is not None:
                return 409, self._final_view()
            if method == "POST" and path.startswith("/api/face/"):
                return self._face(s, path, body)
            if method == "POST" and path.startswith("/api/cal/"):
                return self._calibration(s, path, body)
            if method == "POST" and path == "/api/begin":
                return self._begin(s)
            if method == "POST" and path == "/api/gaze":
                g = self.monitor.gaze() if cfg.EXAM_SHOW_GAZE_DOT and s.begun else None
                return 200, {"gaze": g}
            if method == "POST" and path == "/api/view":
                s.view(str(body.get("qid", "")))
                return 200, {"ok": True}
            if method == "POST" and path == "/api/answer":
                ok = s.answer(str(body.get("qid", "")), body.get("choice"))
                return (200, {"ok": True}) if ok else (409, {"error": "Answer not accepted (time is up?)"})
            if method == "POST" and path == "/api/mark":
                return 200, {"ok": s.mark(str(body.get("qid", "")), bool(body.get("on")))}
            if method == "POST" and path == "/api/event":
                return self._browser_event(s, body)
            if method == "POST" and path == "/api/submit":
                if not s.begun:
                    return 409, {"error": "The exam has not started."}
                self._finish("submitted by candidate")
                return 200, self._final_view()
            return 404, {"error": "Unknown request"}

    def _start(self, body):
        name, cid = str(body.get("name", "")).strip(), str(body.get("candidate_id", "")).strip()
        if not name or not cid or len(name) > 80 or len(cid) > 40:
            return 400, {"error": "Please enter your name and candidate ID."}
        if not body.get("consent"):
            return 400, {"error": "You must accept the monitoring notice to start."}
        if self.session is not None and self.session.finished is None:
            return 409, {"error": "An exam is already in progress on this computer."}
        state = self.monitor.status["state"]
        if state == "error":
            return 503, {"error": "The camera is not working: " + self.monitor.status.get("message", "")
                         + " Fix it, or restart with --no-camera."}
        if state == "starting":
            return 503, {"error": "The camera is still starting. Wait a moment and try again."}
        self.register(name, cid)
        return 200, {"token": self.session.token, "gaze": self.gaze_wanted(), "face": self.face_wanted()}

    def register(self, name, cid):
        """Open a sitting for this candidate (the exam has not begun: the clock starts after the setup steps)."""
        self.session, self.result_path, self._camera_loss_logged = self._new_session(name, cid), None, False
        self.session_number += 1
        log_note("EXAM_REGISTERED", f"{name} ({cid})")
        self._audit("sitting_registered", f"candidate {cid}")
        return self.session

    def _prepare(self, s):
        """What the page needs while it sets up a browser candidate: is the camera working, which steps follow."""
        c = self.monitor.status
        return {"camera": {k: c.get(k) for k in ("state", "message", "faces", "light")},
                "gaze": self.gaze_wanted(), "face": self.face_wanted(), "frame_fps": self.frame_fps(),
                "candidate": s.name, "candidate_id": s.candidate_id, "begun": s.begun, "finished": s.finished is not None}

    def frame_fps(self):
        """How many camera pictures per second the browser should send now: more while the face check and the gaze
        calibration collect readings, fewer during the exam."""
        busy = self.monitor.calibration().get("state") == "running" or self.monitor.face().get("state") == "running"
        return cfg.BROWSER_FRAME_FPS_SETUP if busy else cfg.BROWSER_FRAME_FPS

    def frame(self, token, raw, ip=""):
        """A camera picture from a browser (only the many-candidates host takes them)."""
        return 404, {"error": "This exam does not take camera pictures from a browser."}

    # --------------------------- calibration and begin ---------------------------
    def _calibration(self, s, path, body):
        if s.begun:
            return 409, {"error": "The exam has already started."}
        if path == "/api/cal/start":
            try:
                w, h = int(body.get("w")), int(body.get("h"))
            except (TypeError, ValueError):
                return 400, {"error": "Window size missing."}
            if not (300 <= w <= 10000 and 300 <= h <= 10000):
                return 400, {"error": "Window size out of range."}
            if not self.gaze_wanted():
                return 409, {"error": "Gaze tracking is not available."}
            if not self.monitor.begin_calibration(w, h):
                return 409, {"error": "A calibration is already running."}
            return 200, {"ok": True}
        if path == "/api/cal/status":
            c = self.monitor.calibration()
            return 200, c
        if path == "/api/cal/key":
            self.monitor.press_key(str(body.get("key", "")))
            return 200, {"ok": True}
        if path == "/api/cal/skip":
            if self.rule("gaze"):
                return 403, {"error": "Gaze calibration is required for this exam and cannot be skipped."}
            self.monitor.skip_gaze()
            s.calibration = {"skipped": True, "reason": str(body.get("reason", ""))[:200]}
            s.add_event("system", "GAZE_TRACKING_SKIPPED", s.calibration["reason"])
            log_note("GAZE_TRACKING_SKIPPED", f"{s.name} ({s.candidate_id}) {s.calibration['reason']}")
            return 200, {"ok": True}
        return 404, {"error": "Unknown request"}

    # ------------------------------ face check ------------------------------
    def _face(self, s, path, body):
        if s.begun:
            return 409, {"error": "The exam has already started."}
        if not self.face_wanted():
            return 409, {"error": "Face matching is not available."}
        if path == "/api/face/start":
            if not self.monitor.begin_face_enrol():
                return 409, {"error": "The face check is already running."}
            return 200, {"ok": True}
        if path == "/api/face/status":
            return 200, self.monitor.face()
        if path == "/api/face/skip":
            if self.rule("face_required"):
                return 403, {"error": "The face check is required for this exam."}
            reason = str(body.get("reason", ""))[:200]
            self.monitor.skip_face(reason)
            s.face_match = {"skipped": True, "reason": reason}
            s.add_event("system", "FACE_MATCH_SKIPPED", reason)
            log_note("FACE_MATCH_SKIPPED", f"{s.name} ({s.candidate_id}) {reason}")
            return 200, {"ok": True}
        return 404, {"error": "Unknown request"}

    def calibration_frame(self, token):
        """JPEG of the calibration screen for the page (None when the token is wrong or no picture)."""
        with self.lock:
            if self._auth({"token": token}) is None:
                return None
        return self.monitor.calibration_frame()

    def _begin(self, s):
        if s.begun:
            return 200, {"ok": True}
        if self.browser_camera and self.monitor.status["state"] != "running":
            return 409, {"error": "The camera is not sending pictures. Allow the camera in your browser, "
                                  "check that it is not used by another program, and try again."}
        face = self.monitor.face() if self.face_wanted() else None
        if face is not None and face.get("state") not in ("done", "skipped"):
            return 409, {"error": "Complete the face check first (or choose to continue without it)."}
        if face is not None and face.get("state") == "done":
            s.face_match = self.monitor.face_summary()
            snap = face.get("snapshot")
            s.add_event("system", "FACE_ENROLLED", "reference made at the start", snapshot=snap)
            log_note("FACE_ENROLLED", f"{s.name} ({s.candidate_id}) {s.face_match.get('reference_pictures')} pictures, "
                     f"consistency {s.face_match.get('reference_consistency')}")
        cal = self.monitor.calibration()
        if self.gaze_wanted() and not (cal.get("state") == "done" and cal.get("good")) and cal.get("state") != "skipped":
            return 409, {"error": "Calibrate your gaze first. The exam cannot start without a good calibration."}
        if cal.get("state") == "done":
            s.calibration = {k: v for k, v in cal.items() if k != "state"}
            log_note("GAZE_CALIBRATED", f"{s.name} ({s.candidate_id}) accuracy about "
                     f"{cal.get('accuracy_px')} px on {cal.get('screen')}")
        s.begin()
        self.monitor.begin_exam(self._on_flag, self._context)
        log_note("EXAM_STARTED", f"{s.name} ({s.candidate_id})")
        self._audit("sitting_started", f"candidate {s.candidate_id}")
        return 200, {"ok": True}

    def _browser_event(self, s, body):
        name = str(body.get("name", ""))
        if name not in BROWSER_EVENTS:
            return 400, {"error": "Unknown event"}
        if not s.begun:
            return 200, {"ok": True}      # before the exam starts nothing is recorded
        detail = str(body.get("detail", ""))[:200]
        event = s.add_event("browser", name, detail)
        if BROWSER_EVENTS[name]:
            log_note(name, f"{self._tag(event['question'])}: {detail}" if event["question"] else
                     f"{self.context_prefix}: {detail}".lstrip(": "))
        return 200, {"ok": True}

    # ----------------------------- invigilator view -----------------------------
    def _admin_login(self, body):
        outcome, value = self.auth.login(body.get("key"))
        if outcome == "ok":
            log_note("INVIGILATOR_SIGNED_IN")
            return 200, {"token": value, "title": self.title, "hub": self.room is not None}
        if outcome == "locked":
            wait = max(1, int(round(value)))
            log_note("INVIGILATOR_SIGN_IN_LOCKED", f"too many wrong keys, locked for {wait} s")
            return 429, {"error": f"Too many wrong keys. Wait {wait} seconds and try again.", "retry_seconds": wait}
        log_note("INVIGILATOR_WRONG_KEY")
        return 403, {"error": "That key is not right."}

    def admin_live(self, token):
        """What the invigilator page shows. None if the sign-in token is not valid."""
        if not self.auth.valid(token):
            return None
        return self.live_view()

    def live_view(self):
        """The state of this computer's exam as the invigilator console shows it (also what a candidate
        computer reports to the hub)."""
        with self.lock:
            self._check_time()
            s = self.session
            status = self.monitor.status
            out = {"title": self.title, "exam_id": self.exam_id, "minutes": self.minutes, "off_margin": cfg.GAZE_OFF_MARGIN,
                   "camera": status["state"], "camera_message": status.get("message", ""),
                   "faces": status.get("faces"), "light": status.get("light"),
                   "active": status.get("active", []), "gaze": self.monitor.gaze(),
                   "cal": self.monitor.calibration(), "identity": status.get("identity"),
                   "face": self.monitor.face() if self.face_wanted() else None,
                   "session_number": self.session_number, "session": None}
            if s is not None:
                out["session"] = {
                    "candidate": s.name, "candidate_id": s.candidate_id, "begun": s.begun,
                    "finished": s.finished is not None, "reason": s.finish_reason,
                    "remaining": round(s.remaining(), 1), "question": s.current_number,
                    "answered": len(s.answers), "total": len(s.order),
                    "events": s.events[-60:], "event_count": len(s.events),
                    "score": s.finished["score"] if s.finished else None,
                    "calibration": s.calibration, "face_match": s.face_match}
                out["elapsed"] = round(max(0.0, self.minutes * 60 - s.remaining()), 1) if s.begun else 0.0
            return out

    def admin_history(self, token, limit=12):
        """The last finished candidates (from results/summary.csv), newest first. None if not signed in."""
        if not self.auth.valid(token):
            return None
        path = os.path.join(cfg.EXAM_RESULTS_DIR, "summary.csv")
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        except OSError:
            rows = []
        keep = ("finished", "candidate", "candidate_id", "score", "out_of", "finish_reason", "flag_count")
        return [{k: r.get(k, "") for k in keep} for r in reversed(rows[-limit:])]

    def admin_snapshot(self, token, name):
        """The picture taken when a camera flag fired, as JPEG bytes. Only pictures that belong to the
        current candidate's flags can be asked for, so no other file on the computer is reachable."""
        if not self.auth.valid(token):
            return None
        with self.lock:
            s = self.session
            allowed = set() if s is None else {e.get("snapshot") for e in s.events}
        if not name or name != os.path.basename(name) or name not in allowed:
            return None
        try:
            with open(os.path.join(cfg.SNAPSHOT_DIR, name), "rb") as f:
                return f.read()
        except OSError:
            return None

    # ------------------------------- the room (hub side) -------------------------------
    def hub_post(self, path, token, name, raw, ip):
        """The requests a candidate computer sends to the hub. Returns (status, payload dict) or
        (status, None, jpeg) never; pictures come in as raw bytes."""
        room = self.room
        if room is None:
            return 404, {"error": "This computer is not an invigilator hub."}
        if path == "/api/hub/join":
            body = _json_body(raw)
            outcome, value = room.join(body.get("code"), body.get("label", ""), ip)
            if outcome == "ok":
                return 200, {"token": value, "report_seconds": cfg.ROOM_REPORT_SECONDS, "title": self.title}
            if outcome == "locked":
                wait = max(1, int(round(value)))
                return 429, {"error": f"Too many wrong codes. Wait {wait} seconds.", "retry_seconds": wait}
            if outcome == "full":
                return 503, {"error": "The room is full."}
            return 403, {"error": "That room code is not right."}
        if path == "/api/hub/report":
            reply = room.report(token, _json_body(raw))
            return (200, reply) if reply is not None else (403, {"error": "Not joined"})
        if path == "/api/hub/frame":
            res = room.put_frame(token, raw)
            return {"ok": (200, {"ok": True}), "denied": (403, {"error": "Not joined"}),
                    "not_now": (409, {"error": "No picture is wanted now"}), "bad": (400, {"error": "Not a picture"})}[res]
        if path == "/api/hub/picture":
            res = room.put_picture(token, name, raw)
            return {"ok": (200, {"ok": True}), "denied": (403, {"error": "Not joined"}), "bad": (400, {"error": "Not a picture"})}[res]
        return 404, {"error": "Unknown request"}

    def admin_room(self, token):
        if not self.auth.valid(token) or self.room is None:
            return None
        return {**self.room.summary(), "title": self.title}

    def admin_room_client(self, token, cid):
        if not self.auth.valid(token) or self.room is None:
            return None
        return self.room.detail(cid)

    def admin_room_frame(self, token, cid):
        if not self.auth.valid(token) or self.room is None:
            return None
        return self.room.frame(cid)

    def admin_room_picture(self, token, cid, name):
        if not self.auth.valid(token) or self.room is None:
            return None
        return self.room.picture(cid, name)

    def admin_result(self, token):
        """The finished candidate's full result record, or None."""
        if not self.auth.valid(token):
            return None
        with self.lock:
            s = self.session
            return None if s is None or s.finished is None else s.finished


def _json_body(raw):
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _lan_names():
    import socket
    names = {"127.0.0.1", "localhost", "[::1]", socket.gethostname().lower()}
    try:
        names.add(socket.getfqdn().lower())
    except OSError:
        pass
    return names


class QuietServer(ThreadingHTTPServer):
    """A browser closing its page, or a failed certificate check, is normal: say nothing. Anything else is shown."""
    daemon_threads = True
    https = False
    lecturers_only = False   # the author app's network listener sets this
    admin = True      # False on the listener that candidates reach: it never serves the invigilator's page or requests

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, ssl.SSLError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ExamServer"
        protocol_version = "HTTP/1.1"        # keep-alive: a browser that sends camera pictures should not open a new connection each time
        timeout = 60                         # an idle connection is closed after this many seconds

        def setup(self):
            self.bad_tls = False
            if isinstance(self.request, ssl.SSLSocket):
                try:
                    self.request.settimeout(10)
                    self.request.do_handshake()      # in this connection's own thread, never in the accept loop
                    self.request.settimeout(None)
                except (ssl.SSLError, OSError):
                    self.bad_tls = True
            super().setup()

        def handle(self):
            if not self.bad_tls:
                super().handle()

        def _refuse(self, status, payload):
            """Answer without having read the request body: the connection cannot be reused."""
            self.close_connection = True
            return self._send(status, payload)

        def log_message(self, *args):   # keep the console for flags
            pass

        def _send(self, status, payload, ctype="application/json", raw=None):
            data = raw if raw is not None else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _allowed_host(self):
            """On a loopback-only server only 127.0.0.1 / localhost names are served, which stops a
            web page on another site from reaching the exam through a rebinding trick."""
            host = self.headers.get("Host", "")
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            if cfg.EXAM_HOST not in ("127.0.0.1", "localhost", "::1"):
                # On a network the page may be reached by an address, "localhost", or this computer's own name.
                # Any other name could be a rebinding trick (an attacker's name pointing at this computer).
                import ipaddress
                try:
                    ipaddress.ip_address(name.strip("[]"))
                    return True
                except ValueError:
                    return name.lower() in _lan_names() or name.lower().endswith(".local")
            return name in ("127.0.0.1", "localhost", "[::1]")

        def _allowed_origin(self):
            """Block pages from other sites poking the local server (a browser sends Origin)."""
            if not self._allowed_host():
                return False
            origin = self.headers.get("Origin")
            if not origin:
                return True
            host = self.headers.get("Host", "")
            return origin == f"{'https' if self.server.https else 'http'}://{host}"

        def _admin_blocked(self, path):
            """The invigilator's page and requests answer only on the listener that is open to this computer alone."""
            return not self.server.admin and (path in ("/admin", "/invigilator") or path.startswith("/api/admin/"))

        def do_GET(self):
            if not self._allowed_host():
                return self._send(403, {"error": "Forbidden"})
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            if self._admin_blocked(path):
                return self._send(404, {"error": "Not found"})
            token = self.headers.get("X-Admin-Token", "")
            if path == "/api/cal/frame":
                data = app.calibration_frame(query.get("token", [""])[0])
                if data is None:
                    return self._send(404, {"error": "No picture"})
                return self._send(200, None, "image/jpeg", data)
            if path in ("/api/admin/live", "/api/admin/history", "/api/admin/result"):
                data = {"/api/admin/live": app.admin_live, "/api/admin/history": app.admin_history,
                        "/api/admin/result": app.admin_result}[path](token)
                if data is None and not app.auth.valid(token):
                    return self._send(403, {"error": "Not signed in"})
                if data is None:
                    return self._send(404, {"error": "Nothing to show yet"})
                return self._send(200, data)
            if path in ("/api/admin/room", "/api/admin/room/client"):
                if not app.auth.valid(token):
                    return self._send(403, {"error": "Not signed in"})
                data = app.admin_room(token) if path == "/api/admin/room" else app.admin_room_client(token, query.get("id", [""])[0])
                if data is None:
                    return self._send(404, {"error": "Nothing to show"})
                return self._send(200, data)
            if path in ("/api/admin/room/frame", "/api/admin/room/picture"):
                if not app.auth.valid(token):
                    return self._send(403, {"error": "Not signed in"})
                cid = query.get("id", [""])[0]
                data = (app.admin_room_frame(token, cid) if path.endswith("/frame")
                        else app.admin_room_picture(token, cid, query.get("name", [""])[0]))
                if data is None:
                    return self._send(404, {"error": "No such picture"})
                return self._send(200, None, "image/jpeg", data)
            if path == "/api/admin/snapshot":
                if not app.auth.valid(token):
                    return self._send(403, {"error": "Not signed in"})
                data = app.admin_snapshot(token, query.get("name", [""])[0])
                if data is None:
                    return self._send(404, {"error": "No such picture"})
                return self._send(200, None, "image/jpeg", data)
            if path.startswith("/api/"):
                status, payload = app.handle("GET", path, {})
                return self._send(status, payload)
            name = {"/": "index.html", "/index.html": "index.html", "/admin": "admin.html",
                    "/invigilator": "admin.html"}.get(path, path.lstrip("/"))
            full = os.path.normpath(os.path.join(STATIC_DIR, name))
            if not full.startswith(STATIC_DIR + os.sep) or not os.path.isfile(full):
                return self._send(404, {"error": "Not found"})
            with open(full, "rb") as f:
                self._send(200, None, mimetypes.guess_type(full)[0] or "application/octet-stream", f.read())

        def do_POST(self):
            if not self._allowed_origin():
                return self._refuse(403, {"error": "Forbidden"})
            parts = urlsplit(self.path)
            if self._admin_blocked(parts.path):
                return self._refuse(404, {"error": "Not found"})
            if parts.path.startswith("/api/hub/"):
                return self._hub_post(parts)
            if parts.path == "/api/frame":
                return self._frame_post(parts)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > MAX_BODY:
                    return self._refuse(413, {"error": "Too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._refuse(400, {"error": "Bad request"})
            if parts.path == "/api/admin/room/forget":
                if not app.auth.valid(self.headers.get("X-Admin-Token", "")) or app.room is None:
                    return self._send(403, {"error": "Not signed in"})
                res = app.room.forget(str(body.get("id", "")))
                return self._send({"ok": 200, "missing": 404, "busy": 409}[res], {"result": res})
            status, payload = app.handle("POST", parts.path, body, self.client_address[0])
            self._send(status, payload)

        def _frame_post(self, parts):
            """A camera picture from a browser candidate: the JPEG itself is the body, the token is in the address."""
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._refuse(400, {"error": "Bad request"})
            if length <= 0 or length > cfg.BROWSER_MAX_FRAME:
                return self._refuse(413, {"error": "Too large"})
            raw = self.rfile.read(length)
            status, payload = app.frame(parse_qs(parts.query).get("token", [""])[0], raw, self.client_address[0])
            self._send(status, payload)

        def _hub_post(self, parts):
            """Reports and pictures from the candidates' computers. Bodies can be larger than a page's request."""
            path = parts.path
            limit = MAX_FRAME if path == "/api/hub/frame" else MAX_PICTURE if path == "/api/hub/picture" else MAX_REPORT
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._refuse(400, {"error": "Bad request"})
            if length < 0 or length > limit:
                return self._refuse(413, {"error": "Too large"})
            raw = self.rfile.read(length)
            name = parse_qs(parts.query).get("name", [""])[0]
            status, payload = app.hub_post(path, self.headers.get("X-Hub-Token", ""), name, raw, self.client_address[0])
            self._send(status, payload)
    return Handler


def serve(app, host=None, port=None, tls=None, admin=True):
    """Create the HTTP server (not yet running). `tls` is (certificate file, key file) to serve HTTPS.
    `admin=False` is for the listener open to the network: it refuses the invigilator's page and requests."""
    server = QuietServer((host or cfg.EXAM_HOST, cfg.EXAM_PORT if port is None else port), make_handler(app))
    server.admin = admin
    if tls:
        from .tls import server_context
        server.socket = server_context(*tls).wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        server.https = True
    return server
