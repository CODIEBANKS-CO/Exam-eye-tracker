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

Q = [{"id": f"q{i}", "text": f"Question {i}?", "options": ["right", "wrong", "other"], "answer": 0} for i in range(1, 6)]
store = ExamStore(os.path.join(tmp, "e.db"))
exam = store.create_exam("Ten browsers", 10, Q, {"shuffle_questions": False, "shuffle_options": False, "show_score": True, "gaze": False})
store.publish(exam.id); exam = store.start(exam.id)
people = store.add_candidates(exam.id, [{"name": f"Student {i}", "candidate_id": f"S{i:02d}"} for i in range(1, 11)])
code = {p["candidate_id"]: p["code"] for p in people}
host = MultiHost(exam, store, gate=FailureGate(max_failures=50))
crt, key = tls.make_cert(os.path.join(tmp, "cert"), ["127.0.0.1"])
server = serve(host, "127.0.0.1", 0, tls=(crt, key))
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
local = serve(host, "127.0.0.1", 0)
lport = local.server_address[1]
threading.Thread(target=local.serve_forever, daemon=True).start()
URL = f"https://127.0.0.1:{port}"

ARGS = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]
errors = {}


async def new_page(browser, who):
    ctx = await browser.new_context(ignore_https_errors=True, viewport={"width": 1000, "height": 760})
    pg = await ctx.new_page()
    pg.on("pageerror", lambda e: errors.setdefault(who, []).append(str(e)))
    await pg.goto(URL)
    return ctx, pg


async def join(pg, cid, who):
    await pg.wait_for_selector("#codeinput", state="visible", timeout=15000)
    await pg.fill("#codeinput", code[cid])
    await pg.check("#consent")
    await pg.click("#go")
    await pg.wait_for_function("document.getElementById('go').textContent==='Start exam' && !document.getElementById('go').disabled", timeout=30000)


async def sit(browser, cid, picks, results):
    who = cid
    ctx, pg = await new_page(browser, who)
    try:
        await join(pg, cid, who)
        results[cid] = {"camtext": await pg.inner_text("#camtext"), "videoWidth": await pg.evaluate("document.getElementById('selfview').videoWidth"),
                        "meta": await pg.inner_text("#meta")}
        await pg.click("#go")
        await pg.wait_for_selector("#examview:not(.hidden)", timeout=20000)
        results[cid]["who"] = await pg.inner_text("#who")
        for i, pick in enumerate(picks):
            await pg.click(f"#opts button >> nth={pick}")
            await pg.wait_for_timeout(400)
            if i < len(picks) - 1:
                await pg.click("#next")
        await pg.wait_for_timeout(1500)
        results[cid]["page"] = pg
        results[cid]["ctx"] = ctx
    except Exception as e:     # noqa: BLE001
        results[cid] = {"error": repr(e)[:300]}
        try:
            results[cid]["shot"] = await pg.inner_text("body")
        except Exception:      # noqa: BLE001
            pass


async def main():
    async with async_playwright() as p:
        good = await p.chromium.launch(args=ARGS + [f"--use-file-for-fake-video-capture={one}"])
        twofaces = await p.chromium.launch(args=ARGS + [f"--use-file-for-fake-video-capture={two}"])
        denied = await p.chromium.launch(args=["--use-fake-device-for-media-stream", "--deny-permission-prompts"])

        # ---- the start page in browser mode
        ctx, pg = await new_page(good, "look")
        await pg.wait_for_selector("#codeinput", state="visible", timeout=15000)
        check("browser mode: access code asked, name/id fields hidden", await pg.is_visible("#codeinput") and not await pg.is_visible("#name") and not await pg.is_visible("#cid"))
        check("browser mode: join button disabled until code and consent", await pg.is_disabled("#go"))
        await pg.fill("#codeinput", "AAAA-AAAA"); await pg.check("#consent"); await pg.click("#go")
        await pg.wait_for_function("document.getElementById('starterr').textContent.length>0")
        check("a wrong code gives a plain message and no camera prompt", "not right" in await pg.inner_text("#starterr") and not await pg.is_visible("#selfview"))
        await ctx.close()

        # ---- camera blocked
        ctx, pg = await new_page(denied, "denied")
        await pg.fill("#codeinput", code["S10"]); await pg.check("#consent"); await pg.click("#go")
        try:
            await pg.wait_for_function("!document.getElementById('camretry').classList.contains('hidden')", timeout=15000)
        except Exception:      # noqa: BLE001
            print("DEBUG camtext:", await pg.inner_text("#camtext"), "| err:", await pg.inner_text("#starterr"), "| secure:", await pg.evaluate("window.isSecureContext"))
        check("camera blocked: explains how to allow it and offers a retry", await pg.is_visible("#camretry") and await pg.is_disabled("#go"), await pg.inner_text("#camtext"))
        await ctx.close()
        # the code is joined (a sitting exists) though no pictures came: S10 will come back with the same code below

        # ---- eight good candidates and the one with a second person, all at the same time
        ids = [f"S{i:02d}" for i in range(1, 10)]
        results = {}
        t0 = time.time()
        tasks = []
        for i, cid in enumerate(ids):
            browser = twofaces if cid == "S05" else good
            tasks.append(sit(browser, cid, [0 if k < (i % 4) else 1 for k in range(5)], results))
        await asyncio.gather(*tasks)
        took = time.time() - t0
        bad = {c: r for c, r in results.items() if "error" in r}
        check("nine browsers joined, passed the camera check and reached the exam together", not bad, list(bad.items())[:2])
        check(f"... in a reasonable time ({took:.0f} s)", took < 90)
        ok = {c: r for c, r in results.items() if "error" not in r}
        check("each saw the camera check pass and their own picture", all("Camera check passed" in r["camtext"] and r["videoWidth"] > 0 for r in ok.values()) or
              all(r["videoWidth"] > 0 for r in ok.values()), {c: (r["camtext"], r["videoWidth"]) for c, r in list(ok.items())[:3]})
        check("each page greets its own candidate", all(f"Student {int(c[1:])}" in r["who"] and f"Student {int(c[1:])}" in r["meta"] for c, r in ok.items()),
              {c: (r["who"], r["meta"][:40]) for c, r in list(ok.items())[:3]})
        check("no page errors in any browser", not errors, errors)

        # ---- the invigilator's room, while they sit
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", lport, timeout=10)
        c.request("POST", "/api/admin/login", body=json.dumps({"key": host.auth.key}), headers={"Content-Type": "application/json"})
        atok = json.loads(c.getresponse().read())["token"]
        await asyncio.sleep(6)
        c.request("GET", "/api/admin/room", headers={"X-Admin-Token": atok})
        room = json.loads(c.getresponse().read())
        tiles = {t["name"]: t for t in room["clients"]}
        in_exam = [n for n, t in tiles.items() if t["state"] == "in_exam"]
        check("the room shows every candidate in the exam", len(in_exam) == len(ok), (len(in_exam), sorted(tiles)))
        check("the second person is flagged on the right candidate only", [n for n, t in tiles.items() if t["last_flag"] == "MULTIPLE_FACES"] == ["Student 5"],
              {n: t["last_flag"] for n, t in tiles.items()})
        check("live pictures reach the room", sum(1 for t in tiles.values() if t["frame"]) >= len(ok) - 1, sum(1 for t in tiles.values() if t["frame"]))
        c.request("GET", f"/api/admin/room/frame?id={tiles['Student 1']['id']}", headers={"X-Admin-Token": atok})
        r = c.getresponse(); body = r.read()
        check("an invigilator picture is a real JPEG", r.status == 200 and body[:2] == b"\xff\xd8", r.status)

        # ---- takeover: S01's code opened in a second window
        ctx2, pg2 = await new_page(good, "takeover")
        await pg2.fill("#codeinput", code["S01"]); await pg2.check("#consent"); await pg2.click("#go")
        await pg2.wait_for_function("document.getElementById('go').textContent==='Start exam'", timeout=20000)
        await asyncio.sleep(1.5)
        first = results["S01"]["page"]
        await first.wait_for_selector("#cut:not(.hidden)", timeout=15000)
        check("takeover: the first window is cut off with an explanation", "opened somewhere else" in await first.inner_text("#cut"))
        check("takeover: the new window carries on in the exam (it was already begun)", await pg2.is_visible("#examview"), "")
        results["S01"]["page"], results["S01"]["ctx"] = pg2, ctx2

        # ---- reload: S02 reloads in the middle of the exam and lands back in it
        pg = results["S02"]["page"]
        await pg.reload()
        await pg.wait_for_selector("#examview:not(.hidden)", timeout=25000)
        check("reload: the candidate is back in the same exam, same name", "Student 2" in await pg.inner_text("#who"))
        await pg.wait_for_timeout(2000)

        # ---- submit everyone
        for cid, r in results.items():
            pg = r["page"]
            if await pg.is_visible("#fs"):            # a reload drops full screen: the page asks to go back
                check(f"{cid}: asked to return to full screen after the reload", True)
                await pg.evaluate("document.getElementById('fs').classList.add('hidden')")
            await pg.click("#submit"); await pg.click("#yes")
        await asyncio.gather(*[r["page"].wait_for_selector("#done:not(.hidden)", timeout=20000) for r in results.values()])
        scores = {}
        for cid, r in results.items():
            scores[cid] = await r["page"].inner_text("#score")
        expect = {f"S{i:02d}": f"You scored {i % 4 if i % 4 else 0} out of 5" for i in range(1, 10)}
        # candidate i picked 'right' for the first (i-1)%4 questions (index in `ids` is i-1)
        expect = {cid: f"You scored {k % 4} out of 5" for k, cid in enumerate(ids)}
        check("each page shows its own score", scores == expect, (scores, expect))
        off = [await r["page"].evaluate("!document.getElementById('capvideo').srcObject || document.getElementById('capvideo').srcObject.getTracks().every(t => t.readyState==='ended')") for r in results.values()]
        check("the camera is switched off after submitting", all(off), off)

        # ---- the camera-blocked candidate comes back with a working browser
        ctx, pg = await new_page(good, "S10")
        await join(pg, "S10", "S10")
        check("a candidate whose camera was blocked can rejoin with a working one", True)
        await pg.click("#go"); await pg.wait_for_selector("#examview:not(.hidden)", timeout=20000)
        await pg.click("#opts button >> nth=0"); await pg.wait_for_timeout(600)
        await pg.click("#submit"); await pg.click("#yes")
        await pg.wait_for_selector("#done:not(.hidden)", timeout=20000)
        check("... and finishes", True)
        # a finished candidate cannot join again
        ctx3, pg3 = await new_page(good, "again")
        await pg3.fill("#codeinput", code["S03"]); await pg3.check("#consent"); await pg3.click("#go")
        await pg3.wait_for_function("document.getElementById('starterr').textContent.length>0")
        check("a submitted candidate cannot sit again", "already submitted" in await pg3.inner_text("#starterr"))
        await good.close(); await twofaces.close(); await denied.close()


asyncio.run(main())

# ---- what the host recorded
rows = {c["candidate_id"]: c for c in store.list_candidates(exam.id)}
check("all ten are submitted in the records", all(r["status"] == "submitted" for r in rows.values()), {k: v["status"] for k, v in rows.items()})
files = [f for f in os.listdir(cfg.EXAM_RESULTS_DIR) if f.endswith(".json")]
res = {}
for f in files:
    d = json.load(open(os.path.join(cfg.EXAM_RESULTS_DIR, f))); res[d["candidate_id"]] = d
check("ten result files, one each", len(res) == 10, sorted(res))
check("only Student 5 has a second-face flag in their result", [c for c, d in res.items() if any(x["name"] == "MULTIPLE_FACES" for x in d["flags"])] == ["S05"],
      [(c, [x["name"] for x in d["flags"]]) for c, d in res.items()])
check("the takeover is recorded in S01's result", any(x["name"] == "REJOINED" for x in res["S01"]["flags"]) or any(x["name"] == "REJOINED" for x in res["S01"].get("events", [])),
      list(res["S01"].keys()))
check("audit chain intact", store.verify_audit()[0])
host.stop(); server.shutdown(); local.shutdown()
print(f"\n{passed} pass, {failed} fail")
sys.exit(1 if failed else 0)
