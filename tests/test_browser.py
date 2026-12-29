"""Real Chromium through the real launcher: register, answer, submit, see the result, and the invigilator console."""
import json, os, shutil, signal, socket, subprocess, sys, tempfile, time
from playwright.sync_api import sync_playwright
PROJECT = os.getcwd()
tmp = tempfile.mkdtemp(); work = os.path.join(tmp, "p")
shutil.copytree(PROJECT, work, ignore=shutil.ignore_patterns("__pycache__", "models", "results", "exams.db", "events.csv", "snapshots"))
with socket.socket() as sk:
    sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]
args = sys.argv[1:]
proc = subprocess.Popen([sys.executable, "exam_app.py", "--no-camera", "--no-browser", "--port", str(port)] + args, cwd=work,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
passed = failed = 0
def check(n, c, x=""):
    global passed, failed
    if c: passed += 1; print("PASS", n)
    else: failed += 1; print("FAIL", n, x)
key = None
for _ in range(80):
    line = proc.stdout.readline()
    if "Invigilator key:" in line: key = line.split(":")[1].strip()
    if "Press Ctrl+C" in line: break
url = f"http://127.0.0.1:{port}"
with sync_playwright() as p:
    b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 1100, "height": 800}); pg = ctx.new_page()
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(url)
    pg.wait_for_selector("#name"); pg.wait_for_function("document.getElementById('title').textContent !== 'Online Exam'")
    check("start page shows the exam title", "Software Engineering" in pg.inner_text("#title"), pg.inner_text("#title"))
    pg.fill("#name", "Chrome Tester"); pg.fill("#cid", "ct1"); pg.check("#consent")
    pg.wait_for_function("!document.getElementById('go').disabled")
    pg.click("#go")
    pg.wait_for_selector("#examview:not(.hidden)", timeout=10000)
    check("exam view opens", True)
    n = int(pg.inner_text("#count").split("/")[-1].strip().split()[0]) if "/" in pg.inner_text("#count") else 15
    for i in range(3):
        pg.click("#opts >> nth=0"); pg.click("#next") if i < 2 else None
    pg.click("#submit"); pg.click("#yes")
    pg.wait_for_selector("#done:not(.hidden)", timeout=10000)
    check("done page shown with score", "/" in pg.inner_text("#score") or pg.inner_text("#score").strip() != "", pg.inner_text("#score"))
    check("answered shown", pg.inner_text("#answered").strip() != "")
    check("no page errors", not errs, errs[:2])
    adm = ctx.new_page(); adm.goto(f"{url}/admin#key={key}")
    adm.wait_for_timeout(2500)
    txt = adm.inner_text("body")
    check("console shows the candidate", "Chrome Tester" in txt, txt[:200])
    b.close()
proc.send_signal(signal.SIGINT); proc.communicate(timeout=10)
print(f"\n{passed} pass, {failed} fail"); sys.exit(1 if failed else 0)
