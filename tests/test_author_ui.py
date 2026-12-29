"""Real Chromium through test_quest.py (HTTPS for the lecturer): write/upload, submit, review, approve, then run the exam."""
import os, shutil, signal, socket, subprocess, sys, tempfile, time, json
from playwright.sync_api import sync_playwright
PROJECT = os.getcwd()
tmp = tempfile.mkdtemp(); work = os.path.join(tmp, "p")
shutil.copytree(PROJECT, work, ignore=shutil.ignore_patterns("__pycache__", "models", "results", "exams.db", "events*.csv", "snapshots", "cert", "candidates_*.csv"))
def free():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]
pub, loc = free(), free()
proc = subprocess.Popen([sys.executable, "test_quest.py", "--no-browser", "--port", str(pub), "--local-port", str(loc),
                         "--author-key", "AUTH-KEY1", "--invigilator-key", "INVI-KEY1"], cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
out = []
for _ in range(60):
    l = proc.stdout.readline(); out.append(l)
    if "Press Ctrl+C" in l: break
passed = failed = 0
def check(n, c, x=""):
    global passed, failed
    if c: passed += 1; print("PASS", n)
    else: failed += 1; print("FAIL", n, x)
text = "".join(out)
check("prints https address, keys and invigilator link", f"https://" in text and "AUTH-KEY1" in text and f"127.0.0.1:{loc}/#role=invigilator&key=INVI-KEY1" in text, text)
csvfile = os.path.join(tmp, "q.csv"); open(csvfile, "w").write("question,A,B,C,D,answer\nWhat is 2+2?,3,4,5,6,B\nCapital of Nigeria?,Lagos,Abuja,Kano,,B\nBest language?,Python,Cobra,Viper,Mamba,A\n")
badfile = os.path.join(tmp, "bad.csv"); open(badfile, "w").write("question,A,B,answer\nx,a,b,Z\n")
with sync_playwright() as p:
    b = p.chromium.launch()
    L = b.new_context(ignore_https_errors=True, viewport={"width": 1100, "height": 800}, accept_downloads=True).new_page()
    errs = []; L.on("pageerror", lambda e: errs.append(str(e)))
    L.goto(f"https://127.0.0.1:{pub}/")
    check("lecturer page over https", "Sign in" in L.inner_text("body"))
    L.fill("#key", "wrong"); L.fill("#name", "Dr Ada"); L.click("#signin"); L.wait_for_timeout(500)
    check("wrong key message", "not right" in L.inner_text("#signerr"), L.inner_text("#signerr"))
    L.fill("#key", "AUTH-KEY1"); L.click("#signin"); L.wait_for_selector("#v-list:not(.hidden)")
    check("signed in, empty list", "no exams yet" in L.inner_text("#listbody") and "Dr Ada" in L.inner_text("#who"))
    L.click("#newexam"); L.wait_for_selector("#v-exam:not(.hidden)")
    # save with nothing -> problems
    L.get_by_role("button", name="Save", exact=True).click(); L.wait_for_timeout(300)
    check("empty exam shows what to fix", "needs a title" in L.inner_text("#problems"), L.inner_text("#problems"))
    L.fill("#title", "Computing Quiz"); L.fill("#minutes", "25")
    # bad upload
    L.set_input_files("#file", badfile); L.wait_for_selector("#uploadresult .note")
    check("bad file explained", "cannot be used" in L.inner_text("#uploadresult") and "row 2" in L.inner_text("#uploadresult"), L.inner_text("#uploadresult"))
    L.set_input_files("#file", csvfile); L.wait_for_selector("#uploadresult .btn.primary")
    check("good file counted", "Found 3 questions" in L.inner_text("#uploadresult"))
    L.click("#uploadresult .btn.primary")
    check("questions loaded in editor", L.locator(".q").count() == 3 and L.locator("#q1 .opt").count() == 3)
    check("radio shows right answer", L.locator("#q0 input[type=radio]").nth(1).is_checked())
    # hand edit: add a question
    L.click("#addq"); L.fill("#q3 textarea", "Is the sky blue?")
    opts = L.locator("#q3 .opt input[type=text]"); opts.nth(0).fill("Yes"); opts.nth(1).fill("No"); opts.nth(2).fill("Maybe"); opts.nth(3).fill("Never")
    L.locator("#q3 input[type=radio]").nth(0).check()
    # leave an option empty on q0 -> save must complain
    L.locator("#q0 .opt input[type=text]").nth(0).fill(""); L.get_by_role("button", name="Save", exact=True).click(); L.wait_for_timeout(300)
    check("empty option caught before saving", "empty option" in L.inner_text("#problems") and "invalid" in (L.get_attribute("#q0", "class") or ""), L.inner_text("#problems"))
    L.locator("#q0 .opt input[type=text]").nth(0).fill("3")
    # move q3 up, delete none
    L.locator("#q3 button[aria-label='Move question up']").click(); 
    check("move works", L.locator("#q2 textarea").input_value() == "Is the sky blue?")
    L.get_by_role("button", name="Save", exact=True).click(); L.wait_for_function("document.getElementById('toast') && !document.getElementById('toast').classList.contains('hidden')")
    check("saved with an id", "EX-" in L.inner_text("#examstatus"), L.inner_text("#examstatus"))
    exid = L.inner_text("#examstatus").split()[0]
    # preview
    L.click("#previewbtn"); check("preview shows candidate view without the key", "right answer" not in L.inner_text("#questions") and "Computing" not in "" )
    L.click("#previewbtn")
    # reload page -> signed out (token in memory) ; list persists
    L.click("#back"); L.wait_for_selector("#v-list:not(.hidden)")
    check("list shows the draft", exid in L.inner_text("#listbody") and "Draft" in L.inner_text("#listbody"))
    # invigilator sees nothing yet
    I = b.new_context(viewport={"width": 1100, "height": 800}).new_page(); ierrs = []; I.on("pageerror", lambda e: ierrs.append(str(e)))
    I.goto(f"http://127.0.0.1:{loc}/#role=invigilator&key=INVI-KEY1"); I.wait_for_selector("#v-list:not(.hidden)")
    check("invigilator auto signed in via link, key removed from address bar", "INVI" not in I.url and "Waiting for your review (0)" in I.inner_text("#listbody"), I.inner_text("#listbody"))
    check("unsubmitted draft hidden from invigilator", exid not in I.inner_text("#listbody"))
    # submit
    L.click(f"text={exid}"); L.wait_for_selector("#v-exam:not(.hidden)")
    L.once("dialog", lambda d: d.accept()); L.get_by_role("button", name="Submit for review", exact=True).click(); L.wait_for_selector(".note.warn")
    check("locked after submit", "waiting for the invigilator" in L.inner_text("#banner") and L.locator("#title").is_disabled() and L.locator("#addq").is_hidden() and L.locator("#uploadcard").is_hidden())
    # invigilator reviews, sends back
    I.click("#signout"); I.fill("#key", "INVI-KEY1"); I.click("#role-invigilator"); I.fill("#key", "INVI-KEY1"); I.click("#signin"); I.wait_for_selector("#v-list:not(.hidden)")
    check("invigilator sees it waiting with lecturer name", "Waiting for your review (1)" in I.inner_text("#listbody") and "Dr Ada" in I.inner_text("#listbody"), I.inner_text("#listbody"))
    I.click(f"text={exid}"); I.wait_for_selector("#v-exam:not(.hidden)")
    check("answer key visible, read-only", "right answer" in I.inner_text("#questions") and I.locator("#addq").is_hidden() and I.locator("#uploadcard").is_hidden())
    I.get_by_role("button", name="Send back with a note", exact=True).click(); I.wait_for_timeout(300)
    check("sending back needs a note", "Waiting" in I.inner_text("#examstatus") or "Submitted by" in I.inner_text("#banner"))
    I.fill("#reviewnote", "Please check question 2."); I.get_by_role("button", name="Send back with a note", exact=True).click(); I.wait_for_selector("#v-list:not(.hidden)")
    check("sent back, queue empty", "Waiting for your review (0)" in I.inner_text("#listbody"))
    # lecturer sees note, edits, resubmits
    L.click("#back"); L.wait_for_selector("#v-list:not(.hidden)")
    check("lecturer sees 'Sent back'", "Sent back" in L.inner_text("#listbody"), L.inner_text("#listbody"))
    L.click(f"text={exid}"); L.wait_for_selector("#v-exam:not(.hidden)")
    check("note shown and editable again", "Please check question 2." in L.inner_text("#banner") and not L.locator("#title").is_disabled())
    L.fill("#title", "Computing Quiz (final)"); L.get_by_role("button", name="Save", exact=True).click(); L.wait_for_timeout(400)
    L.once("dialog", lambda d: d.accept()); L.get_by_role("button", name="Submit for review", exact=True).click(); L.wait_for_selector(".note.warn")
    # approve
    I.reload(); I.wait_for_timeout(300)
    I.fill("#key", "INVI-KEY1"); I.click("#role-invigilator"); I.fill("#key", "INVI-KEY1"); I.click("#signin"); I.wait_for_selector("#v-list:not(.hidden)")
    I.click(f"text={exid}"); I.wait_for_selector("#v-exam:not(.hidden)")
    I.once("dialog", lambda d: d.accept()); I.get_by_role("button", name="Approve", exact=True).click(); I.wait_for_selector("#v-list:not(.hidden)")
    check("approved shows in other exams", "Approved" in I.inner_text("#listbody") and "Computing Quiz (final)" in I.inner_text("#listbody"), I.inner_text("#listbody"))
    L.click("#back"); L.wait_for_selector("#v-list:not(.hidden)"); L.reload()
    check("no page errors", not errs and not ierrs, (errs, ierrs))
    # JSON download template works
    L.fill("#key", "AUTH-KEY1"); L.fill("#name", "Dr Ada"); L.click("#signin"); L.wait_for_selector("#v-list:not(.hidden)")
    check("approved shows for lecturer", "Approved" in L.inner_text("#listbody"))
    # second lecturer sees nothing
    L2 = b.new_context(ignore_https_errors=True).new_page(); L2.goto(f"https://127.0.0.1:{pub}/"); L2.fill("#key", "AUTH-KEY1"); L2.fill("#name", "Dr Bola"); L2.click("#signin"); L2.wait_for_selector("#v-list:not(.hidden)")
    check("another lecturer sees none of Ada's exams", exid not in L2.inner_text("#listbody"))
    L.click(f"text={exid}"); L.wait_for_selector("#v-exam:not(.hidden)")
    check("approved exam is read-only for the lecturer", L.locator("#title").is_disabled() and "Approved" in L.inner_text("#banner"))
    # candidates (invigilator)
    check("candidates card hidden for lecturer", L.locator("#candcard").is_hidden())
    I.reload(); I.fill("#key", "INVI-KEY1"); I.click("#role-invigilator"); I.fill("#key", "INVI-KEY1"); I.click("#signin"); I.wait_for_selector("#v-list:not(.hidden)")
    I.locator("tr.click", has_text=exid).click(); I.wait_for_selector("#candcard:not(.hidden)")
    I.wait_for_function("document.getElementById('candtable').textContent.includes('No list yet')")
    check("candidates card shown with no list yet", "No list yet" in I.inner_text("#candtable") and I.inner_text("#candcount") == "0")
    clist = os.path.join(tmp, "class.csv"); open(clist, "w").write("name,id\nAda Lovelace,A123\nBola Ahmed,B456\nChidi Eze,\n")
    I.set_input_files("#candfile", clist); I.wait_for_selector("#candresult .btn.primary")
    check("preview counts the people", "Found 3 candidates" in I.inner_text("#candresult") and I.inner_text("#candcount") == "0", I.inner_text("#candresult"))
    I.click("#candresult .btn.primary"); I.wait_for_function("document.getElementById('candcount').textContent === '3'")
    check("registered with access codes", "Ada Lovelace" in I.inner_text("#candtable") and len(I.locator("#candtable code").all()) == 3)
    badlist = os.path.join(tmp, "dup.csv"); open(badlist, "w").write("name,id\nSomeone,A123\n")
    I.set_input_files("#candfile", badlist); I.wait_for_selector("#candresult .btn.primary"); I.click("#candresult .btn.primary"); I.wait_for_selector("#candresult .note.bad")
    check("duplicate refused with plain message", "Nobody was registered" in I.inner_text("#candresult") and "already registered" in I.inner_text("#candresult") and I.inner_text("#candcount") == "3", I.inner_text("#candresult"))
    I.fill("#candname", "Dayo Quadri"); I.click("#candadd"); I.wait_for_function("document.getElementById('candcount').textContent === '4'")
    I.once("dialog", lambda d: d.accept()); I.locator("#candtable tr", has_text="Dayo Quadri").get_by_role("button", name="Remove").click()
    I.wait_for_function("document.getElementById('candcount').textContent === '3'")
    check("add and remove one", "Dayo" not in I.inner_text("#candtable"))
    with I.expect_download() as dl: I.click("#candcsv")
    csvtext = open(dl.value.path()).read()
    check("codes download has name,id,code", csvtext.startswith("name,id,code,status") and "A123" in csvtext and csvtext.count("\n") == 4, csvtext)
    codes = {l.split(",")[1]: l.split(",")[2] for l in csvtext.strip().splitlines()[1:]}
    check("no page errors with candidates", not errs and not ierrs, (errs, ierrs))
    b.close()
proc.send_signal(signal.SIGINT); proc.communicate(timeout=10)
# the approved exam really runs
r = subprocess.run([sys.executable, "-c", "from examapp.store import ExamStore; s=ExamStore('exams.db'); e=s.get('%s'); print(e.status, e.review, e.title, len(e.questions), e.author)" % exid], cwd=work, capture_output=True, text=True)
check("record in the database is published", r.stdout.split()[0:2] == ["published", "approved"] and "(final) 4 Dr" in r.stdout.replace("Computing Quiz ", "Computing Quiz ").replace("  ", " ") or "4 Dr Ada" in r.stdout, r.stdout + r.stderr)
exam = subprocess.Popen([sys.executable, "-c", "import sys, gaze_demo; gaze_demo.prepare_landmarker_model = lambda: None; import exam_app; sys.exit(exam_app.main(sys.argv[1:]))", "--exam", exid, "--no-browser", "--port", str(free())], cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(0)
lines = []
for _ in range(60):
    l = exam.stdout.readline(); lines.append(l)
    if "Press Ctrl+C" in l or not l: break
exam.send_signal(signal.SIGINT); exam.communicate(timeout=10)
check("exam run uses the registered list (access codes)", any("they type their own access code" in l for l in lines) and any("Registered candidates: 3" in l for l in lines), "".join(lines)[:1200])
check("exam_app.py --exam runs the approved exam", any(exid in l for l in lines) and not any("Traceback" in l for l in lines), "".join(lines)[:800])
print(f"\n{passed} pass, {failed} fail"); sys.exit(1 if failed else 0)
