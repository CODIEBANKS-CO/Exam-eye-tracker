"""
simulate.py - a rehearsal with many pretend students on THIS computer, with the real exam program.

It starts the real exam server (the one `python exam_app.py` starts, with the real face model) and a second program
that pretends to be students: they join one after another, as students do, and each sends camera pictures like a
browser does. Every few seconds it prints what the exam computer is coping with, until the number of students you asked
for is in. Nothing is saved and no real exam record is touched.

    python simulate.py                    5, 10, 15 ... up to 50 students, one picture of your face from the webcam
    python simulate.py --image me.jpg     use a photo with one face instead of the webcam
    python simulate.py --students 30 --fps 2        see what 2 pictures per second each would do
    python simulate.py --no-https                   plain HTTP (skips the encryption work: a little optimistic)
    python simulate.py --workers -1                 no limit on face model runs at once (compare with the default)
    python simulate.py --workers 4                  at most 4 at once

The exam computer now slows the browsers down by itself when it falls behind ("asked" is the pictures per second each
student is asked to send, 4 when it copes; --fps forces a fixed rate and switches that off for the test).

Read the table like this: "analysed/s per student" should stay close to "sent/s per student". When the exam computer
falls behind, pictures are dropped ("dropped %" rises) - the exam still runs, but the checks see fewer pictures. The
verdict column says OK, SLOW or OVERLOADED, from the worse of two things: pictures dropped (the analysis cannot keep
up) and pictures the students could not manage to send as often as asked ("wanted/s" against "sent/s": the exam computer
answers each picture too slowly). Under 10% is OK, 10-40% SLOW, over 40% OVERLOADED.

What it does not include: the face check and the gaze calibration (the pretend students cannot do them), and the
invigilator's browser open on the grid. Both add a little. The pretend students run on this same computer and use a
little of its power, so the result is slightly cautious.
"""

import argparse
import http.client
import json
import os
import random
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import math
from urllib.parse import urlsplit


# =========================================================================== the pretend students
def client_main(url, jpeg_path, students, step, step_seconds, fps_override):
    """One thread per pretend student. Prints one JSON line per window with what the students saw."""
    parts = urlsplit(url)
    https = parts.scheme == "https"
    context = ssl._create_unverified_context() if https else None
    jpeg = open(jpeg_path, "rb").read()
    lock = threading.Lock()
    stats = {"sent": 0, "errors": 0, "lat": [], "joined": 0, "refused": ""}
    stop = threading.Event()
    t0 = time.time()

    def connect():
        if https:
            return http.client.HTTPSConnection(parts.hostname, parts.port, context=context, timeout=15)
        return http.client.HTTPConnection(parts.hostname, parts.port, timeout=15)

    def call(conn, method, path, body=None, headers=None):
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        try:
            return resp.status, json.loads(data or b"{}")
        except ValueError:
            return resp.status, {}

    def student(index):
        time.sleep(max(0.0, t0 + (index // step) * step_seconds + random.random() * 1.5 - time.time()))
        conn = connect()
        try:
            body = json.dumps({"name": f"Pretend Student {index + 1:03d}", "candidate_id": f"SIM{index + 1:03d}", "consent": True})
            status, data = call(conn, "POST", "/api/join", body, {"Content-Type": "application/json"})
        except (OSError, http.client.HTTPException) as e:
            with lock:
                stats["refused"] = f"could not join: {e}"
            return
        if status != 200 or "token" not in data:
            with lock:
                stats["refused"] = str(data.get("error") or status)
            return
        token, fps = data["token"], fps_override or 4.0
        with lock:
            stats["joined"] += 1
        next_at = time.time()
        while not stop.is_set():
            started = time.perf_counter()
            try:
                status, data = call(conn, "POST", f"/api/frame?token={token}", jpeg, {"Content-Type": "image/jpeg"})
                ok = status == 200
                if ok and not fps_override and isinstance(data.get("fps"), (int, float)):
                    fps = max(0.5, float(data["fps"]))
            except (OSError, http.client.HTTPException):
                ok = False
                try:
                    conn.close()
                except OSError:
                    pass
                conn = connect()
            with lock:
                stats["sent" if ok else "errors"] += 1
                if ok:
                    stats["lat"].append(time.perf_counter() - started)
            next_at += 1.0 / fps
            delay = next_at - time.time()
            if delay < -1.0:                      # far behind: do not try to catch up in a burst
                next_at = time.time()
                delay = 0
            if delay > 0:
                stop.wait(delay)

    threads = [threading.Thread(target=student, args=(i,), daemon=True) for i in range(students)]
    for t in threads:
        t.start()
    last = time.time()
    try:
        while True:
            time.sleep(1.0)
            now = time.time()
            if now - last < step_seconds:
                continue
            with lock:
                lat = sorted(stats["lat"])
                line = {"joined": stats["joined"], "sent": stats["sent"], "errors": stats["errors"], "refused": stats["refused"],
                        "seconds": now - last, "avg_ms": 1000 * sum(lat) / len(lat) if lat else 0.0,
                        "p95_ms": 1000 * lat[int(0.95 * (len(lat) - 1))] if lat else 0.0}
                stats["sent"] = stats["errors"] = 0
                stats["lat"] = []
            last = now
            print(json.dumps(line), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


# =========================================================================== the exam computer
class Quiet:
    """Hides the exam program's own one-line notices ([NOTE] ..., Connected ...) so the table stays readable."""

    def __init__(self, out):
        self.out, self.buffer = out, ""

    def write(self, text):
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if not line.startswith(("[NOTE]", "Connected to the invigilator")):
                self.out.write(line + "\n")
        return len(text)

    def flush(self):
        self.out.flush()


def main(argv=None):
    p = argparse.ArgumentParser(description="Rehearse an exam with many pretend students on this computer.")
    p.add_argument("--students", type=int, default=50, help="how many pretend students to end with (default 50)")
    p.add_argument("--step", type=int, default=5, help="how many join at a time (default 5)")
    p.add_argument("--step-seconds", type=float, default=12.0, help="seconds between groups, and between table rows (default 12)")
    p.add_argument("--fps", type=float, help="pictures per second each student sends (default: what the exam asks for, 4)")
    p.add_argument("--image", help="a picture with one face in it, instead of the webcam")
    p.add_argument("--workers", type=int, help="most pictures the face model works on at once: 0 = automatic (the default), -1 = no limit")
    p.add_argument("--no-https", action="store_true", help="plain HTTP instead of HTTPS")
    p.add_argument("--client", nargs=6, metavar=("URL", "JPEG", "STUDENTS", "STEP", "SECONDS", "FPS"), help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    if args.client:
        url, jpeg, n, step, secs, fps = args.client
        return client_main(url, jpeg, int(n), int(step), float(secs), float(fps) or None) or 0

    # ---- the real exam computer, with its results kept in a throw-away folder
    from facelib import config as cfg
    import gaze_demo
    gaze_demo.prepare_landmarker_model()
    from bench import get_picture
    jpeg = get_picture(args)
    tmp = tempfile.mkdtemp(prefix="simulate_")
    cfg.EXAM_RESULTS_DIR = os.path.join(tmp, "results")
    cfg.SNAPSHOT_DIR = os.path.join(tmp, "snapshots")
    cfg.LOG_FILE = os.path.join(tmp, "events.csv")
    if args.workers is not None:
        cfg.ANALYSIS_WORKERS = args.workers
    from facelib import gate
    cfg.EXAM_GAZE = False                  # the pretend students cannot calibrate
    cfg.EXAM_FACE_MATCH = False
    from examapp.store import ExamStore
    from examapp.multi import MultiHost
    from examapp.server import serve
    with open(os.path.join(cfg.BASE_DIR, "questions.json"), encoding="utf-8") as f:
        questions = json.load(f)["questions"][:15]
    store = ExamStore(os.path.join(tmp, "rehearsal.db"))
    exam = store.create_exam("Rehearsal", 60, questions, {"gaze": False, "face_required": False})
    store.publish(exam.id)
    exam = store.start(exam.id)
    host = MultiHost(exam, store, open_join=True, names_file=os.path.join(tmp, "names.csv"), max_sittings=args.students + 10)
    tls = None
    if not args.no_https:
        from examapp.tls import make_cert
        tls = make_cert(os.path.join(tmp, "cert"), ["127.0.0.1"])
    server = serve(host, "127.0.0.1", 0, tls=tls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"{'http' if args.no_https else 'https'}://127.0.0.1:{server.server_address[1]}"

    jpeg_path = os.path.join(tmp, "face.jpg")
    with open(jpeg_path, "wb") as f:
        f.write(jpeg)
    client = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--client", url, jpeg_path, str(args.students), str(args.step),
                               str(args.step_seconds), str(args.fps or 0)], stdout=subprocess.PIPE, text=True)
    lines, got = [], threading.Condition()

    def read_client():
        for line in client.stdout:
            try:
                data = json.loads(line)
            except ValueError:
                continue
            with got:
                lines.append(data)
                got.notify_all()
    threading.Thread(target=read_client, daemon=True).start()

    try:
        import psutil
        proc = psutil.Process()
    except ImportError:
        psutil = proc = None
    sys.stdout = Quiet(sys.__stdout__)
    lim = gate.limit()
    print(f"Rehearsal: up to {args.students} pretend students, {args.step} more every {args.step_seconds:g} s. "
          f"Processor cores: {os.cpu_count()}. Face model runs at once: {lim if lim else 'no limit'}.\n")
    print(f"{'students':>8} {'asked':>6} {'wanted/s':>8} {'sent/s':>7} {'analysed/s':>10} {'per student':>11} {'dropped %':>9} {'send ms':>8} {'cores':>6} {'RAM MB':>7}  verdict")
    rows, last_counts, windows = [], {}, math.ceil(args.students / args.step) + 2
    last_cpu = time.process_time()
    last_time = time.time()
    seen = 0
    for _ in range(windows):
        with got:
            while len(lines) <= seen and client.poll() is None:
                got.wait(1.0)
            if len(lines) <= seen:
                print("The pretend students stopped. Nothing more to show.")
                break
            c = lines[seen]
            seen += 1
        now, cpu = time.time(), time.process_time()
        received = dropped = 0
        with host._sit_lock:
            sittings = list(host.sittings.items())
        for cid, sitting in sittings:
            r, d = sitting.monitor.feed.received, sitting.monitor.feed.dropped
            pr, pd = last_counts.get(cid, (0, 0))
            received += r - pr
            dropped += d - pd
            last_counts[cid] = (r, d)
        wall = max(now - last_time, 0.001)
        n = len(sittings)
        analysed = max(received - dropped, 0)
        drop_pct = 100.0 * dropped / received if received else 0.0
        rate = args.fps or host._fps_for(cfg.BROWSER_FRAME_FPS)       # what the exam computer asks the browsers for now
        wanted = n * rate
        short = 100.0 * (1 - (received / wall) / wanted) if wanted else 0.0   # pictures the students could not manage to send
        worst = max(drop_pct, short)
        verdict = "OK" if worst < 10 else "SLOW" if worst < 40 else "OVERLOADED"
        if short >= 10:
            verdict += " (pictures arrive late)"
        if c.get("errors") and c["errors"] > c["sent"] * 0.05:
            verdict += " (pictures failing)"
        ram = "-" if proc is None else f"{proc.memory_info().rss / 1e6:.0f}"
        per = analysed / wall / n if n else 0.0
        print(f"{n:>8} {rate:>6.1f} {wanted:>8.0f} {received / wall:>7.1f} {analysed / wall:>10.1f} {per:>11.2f} {drop_pct:>9.0f} {c['avg_ms']:>8.0f} "
              f"{(cpu - last_cpu) / wall:>6.1f} {ram:>7}  {verdict}")
        rows.append({"students": n, "drop": drop_pct, "per": per, "verdict": verdict, "ok": worst < 10, "rate": rate})
        if c.get("refused"):
            print(f"          (a student was refused: {c['refused']})")
        last_cpu, last_time = cpu, now

    sys.stdout = sys.__stdout__
    client.terminate()
    host.stop()
    server.shutdown()
    print()
    if rows:
        last, base = rows[-2:], cfg.BROWSER_FRAME_FPS
        final = rows[-1]
        if all(r["ok"] for r in last) and final["students"] >= args.students:
            if final["rate"] >= (args.fps or base) - 0.05:
                print(f"All {args.students} pretend students were watched without falling behind, at {final['rate']:g} pictures per second each.")
            else:
                print(f"All {args.students} students were watched, but only because the exam computer asked them for fewer pictures: "
                      f"{final['rate']:g} per second each instead of {args.fps or base:g}.")
        else:
            print(f"With {final['students']} students this computer was still falling behind at the end ({final['verdict']}), "
                  f"even asking for {final['rate']:g} pictures per second each.")
        print("Send me this table. Try --fps 2 as well to see what a lower picture rate gains.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
