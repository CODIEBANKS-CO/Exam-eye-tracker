"""Ten real Chromium windows as ten candidates, joining by access code over HTTPS, with fake cameras.
The face model is the stand-in from multi_test (colour of the camera picture = number of faces); everything else is real:
the page, the camera pipeline in the browser, the pictures over HTTPS, the host, the sittings, the invigilator's room.
Run from the project folder."""
import asyncio, json, os, struct, sys, tempfile, threading, time, types
import numpy as np

sys.path.insert(0, os.getcwd())
from facelib import config as cfg
import gaze_demo
from facelib import analysis
from mediapipe.tasks.python import vision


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

from examapp.store import ExamStore
from examapp.multi import MultiHost, FailureGate
from examapp.server import serve
from examapp import tls
from playwright.async_api import async_playwright

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name, extra)


tmp = tempfile.mkdtemp()
cfg.EXAM_RESULTS_DIR = os.path.join(tmp, "results")
cfg.SNAPSHOT_DIR = os.path.join(tmp, "snapshots")
cfg.LOG_FILE = os.path.join(tmp, "events.csv")


def y4m(path, rgb, w=640, h=480, frames=10):
    r, g, b = rgb
    y = int(0.299 * r + 0.587 * g + 0.114 * b); u = int(128 - 0.1687 * r - 0.3313 * g + 0.5 * b); v = int(128 + 0.5 * r - 0.4187 * g - 0.0813 * b)
    with open(path, "wb") as f:
        f.write(f"YUV4MPEG2 W{w} H{h} F10:1 Ip A1:1 C420jpeg\n".encode())
        for _ in range(frames):
            f.write(b"FRAME\n")
            f.write(bytes([y]) * (w * h)); f.write(bytes([u]) * (w * h // 4)); f.write(bytes([v]) * (w * h // 4))


one, two = os.path.join(tmp, "one.y4m"), os.path.join(tmp, "two.y4m")
y4m(one, (110, 100, 100)); y4m(two, (220, 100, 100))


import csv, asyncio
Q = json.load(open("questions.json"))["questions"][:15]
store = ExamStore(os.path.join(tmp, "e.db"))
exam = store.create_exam("Demo", 10, Q, {"gaze": False}); store.publish(exam.id); exam = store.start(exam.id)
names = os.path.join(tmp, "candidates.csv")
host = MultiHost(exam, store, open_join=True, names_file=names)
crt, key = tls.make_cert(os.path.join(tmp, "cert"), ["127.0.0.1"])
server = serve(host, "127.0.0.1", 0, tls=(crt, key)); port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"https://127.0.0.1:{port}"
st, info = host.handle("GET", "/api/info", {})
check("info says open join", info["open_join"] is True)
check("join without a name is refused", host.handle("POST", "/api/join", {"consent": True}, "1")[0] == 400)
check("join without consent is refused", host.handle("POST", "/api/join", {"name": "A B", "candidate_id": "X1"}, "1")[0] == 400 and not os.path.exists(names))
ARGS = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", f"--use-file-for-fake-video-capture={one}"]


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=ARGS)
        pages = []
        for n, (name, cid) in enumerate([("Ada Lovelace", "A001"), ("Tunde Bello", "A002"), ("Chi Okafor", "A003")]):
            ctx = await b.new_context(ignore_https_errors=True); pg = await ctx.new_page(); await pg.goto(URL)
            await pg.wait_for_selector("#name", state="visible")
            check(f"{name}: sees name and ID fields, no code field", await pg.is_visible("#cid") and not await pg.is_visible("#codeinput"))
            await pg.fill("#name", name); await pg.fill("#cid", cid); await pg.check("#consent")
            await pg.click("#go")
            await pg.wait_for_function("document.getElementById('go').textContent==='Start exam' && !document.getElementById('go').disabled", timeout=30000)
            await pg.click("#go"); await pg.wait_for_selector("#examview:not(.hidden)", timeout=20000)
            check(f"{name}: in the exam with their own name", name in await pg.inner_text("#who"))
            pages.append((name, pg))
        ctx = await b.new_context(ignore_https_errors=True); pg = await ctx.new_page(); await pg.goto(URL)
        await pg.wait_for_selector("#name", state="visible")
        await pg.fill("#name", "Someone Else"); await pg.fill("#cid", "a001"); await pg.check("#consent"); await pg.click("#go")
        await pg.wait_for_function("document.getElementById('starterr').textContent.length>0")
        check("an ID already used by another name is refused", "already used" in await pg.inner_text("#starterr"))
        await pg.fill("#name", "ada lovelace"); await pg.click("#go")
        await pg.wait_for_function("document.getElementById('go').textContent==='Start exam'", timeout=20000)
        await pages[0][1].wait_for_selector("#cut:not(.hidden)", timeout=15000)
        check("the same name and ID again takes the sitting over", True)
        for name, pg in pages[1:]:
            await pg.click("#opts button >> nth=0"); await pg.wait_for_timeout(500)
            await pg.click("#submit"); await pg.click("#yes"); await pg.wait_for_selector("#done:not(.hidden)", timeout=20000)
        await b.close()


asyncio.run(main())
rows = list(csv.DictReader(open(names, newline="", encoding="utf-8")))
check("the names file was written while they joined", [r["name"] for r in rows] == ["Ada Lovelace", "Tunde Bello", "Chi Okafor"], rows)
check("the names file has ID, code and status", all(r["id"] and r["code"] and r["status"] for r in rows) and {r["status"] for r in rows} == {"in_progress", "submitted"}, rows)
check("two results saved", len([f for f in os.listdir(cfg.EXAM_RESULTS_DIR) if f.endswith(".json")]) == 2)
host.stop(); server.shutdown()
print(f"\n{passed} pass, {failed} fail"); sys.exit(1 if failed else 0)
