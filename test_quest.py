"""
test_quest.py - the lecturer's side of the exam: write or upload the questions, outside exam time.

    python test_quest.py                 start it on the exam computer; it prints the addresses and two keys

  * The LECTURER opens the https address on their own computer (same network), accepts the browser's one-time
    certificate warning, signs in with the lecturer key and their name, and writes the exam or uploads a question
    file (JSON or CSV). When it is finished they press "Submit for review".
  * The INVIGILATOR (this computer: the link it prints opens by itself) reviews the submitted exam with the answer
    key, and approves it (it is published and ready) or sends it back to the lecturer with a note.

  Then, on the exam day:  python exam_app.py --exam EX-XXXXXX

    python test_quest.py --db exams.db --port 8444 --no-https --no-browser
    python test_quest.py --author-key KEY --invigilator-key KEY        fixed keys instead of new ones each time

The keys are made fresh each time this program starts. Give the lecturer key only to lecturers.
"""

import argparse
import os
import sys
import threading
import webbrowser

from facelib import config as cfg
from examapp.auth import make_key


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Write and review exams (outside exam time).")
    p.add_argument("--db", metavar="FILE", help="exam records file (default: exams.db)")
    p.add_argument("--port", type=int, help=f"port the lecturers use (default {cfg.AUTHOR_HTTPS_PORT})")
    p.add_argument("--local-port", type=int, help=f"port of the invigilator's page on this computer (default {cfg.AUTHOR_LOCAL_PORT})")
    p.add_argument("--no-https", action="store_true", help="plain HTTP for the lecturers (testing only: keys and questions are then readable on the network)")
    p.add_argument("--no-browser", action="store_true", help="do not open the invigilator's page by myself")
    p.add_argument("--author-key", help="use this lecturer key instead of a new one")
    p.add_argument("--invigilator-key", help="use this invigilator key instead of a new one")
    return p.parse_args(argv)


def build(args):
    from examapp.authorapp import AuthorApp
    from examapp.store import ExamStore
    store = ExamStore(args.db or cfg.EXAM_DB_FILE)
    return AuthorApp(store, args.author_key, args.invigilator_key), store


def main(argv=None):
    args = parse_args(argv)
    from exam_app import lan_addresses
    from examapp import authorapp
    app, store = build(args)
    port = args.port or cfg.AUTHOR_HTTPS_PORT
    tls = None
    if not args.no_https:
        from examapp.tls import make_cert
        tls = make_cert(os.path.join(cfg.BASE_DIR, "cert"), lan_addresses())
    try:
        public = authorapp.serve(app, "0.0.0.0", port, tls=tls, lecturers_only=True)
        local = authorapp.serve(app, "127.0.0.1", args.local_port or cfg.AUTHOR_LOCAL_PORT)
    except OSError as e:
        print(f"Cannot start on port {port} or {args.local_port or cfg.AUTHOR_LOCAL_PORT}: {e}. Try --port 9444.")
        return 1
    scheme = "http" if args.no_https else "https"
    link = f"http://127.0.0.1:{local.server_address[1]}/#role=invigilator&key={app.invigilator_key}"
    print("Exam author and review page.")
    print("  Lecturers open one of these addresses in their browser:")
    for ip in lan_addresses():
        print(f"      {scheme}://{ip}:{port}")
    if not args.no_https:
        print("  Their browser shows a one-time warning (\"Your connection is not private\"): choose Advanced, then Continue.")
    print(f"  Lecturer key:      {app.author_key}      (give it to the lecturers; they also type their name)")
    print(f"  Invigilator key:   {app.invigilator_key}")
    print(f"  Invigilator link:  {link}   (keep private; opens on this computer only)")
    print(f"  Exam records file: {os.path.abspath(store.path)}")
    print("  Allow this program through the firewall when the computer asks (port %d)." % port)
    print("Press Ctrl+C here to stop.")
    threading.Thread(target=local.serve_forever, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(link)).start()
    try:
        public.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        public.server_close()
        local.shutdown()
        local.server_close()
        store.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
