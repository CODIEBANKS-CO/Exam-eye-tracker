"""Run every test script in this folder and print one line each.

    python tests/run_all.py            all of them (the browser ones need: pip install playwright; playwright install chromium)
    python tests/run_all.py store multi   only the named ones (test_store.py, test_multi.py)

Run it from the project folder. Each script prints PASS or FAIL lines and a total like "103 pass, 0 fail".
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
NEEDS_BROWSER = {"author_ui", "browser", "ten_browsers", "demo"}


def main(argv):
    names = argv or sorted(f[5:-3] for f in os.listdir(HERE) if f.startswith("test_") and f.endswith(".py"))
    have_browser = True
    try:
        import playwright  # noqa: F401
    except ImportError:
        have_browser = False
    bad = 0
    for name in names:
        if name in NEEDS_BROWSER and not have_browser:
            print(f"{name:14} skipped (playwright is not installed)")
            continue
        run = subprocess.run([sys.executable, os.path.join(HERE, f"test_{name}.py")], cwd=ROOT,
                             capture_output=True, text=True, timeout=900)
        text = run.stdout + run.stderr
        total = re.findall(r"(\d+) pass, (\d+) fail", text)
        if total:
            ok, fail = map(int, total[-1])
            print(f"{name:14} {ok} pass, {fail} fail")
            bad += fail > 0 or run.returncode != 0
        else:
            print(f"{name:14} {'ok' if run.returncode == 0 else 'FAILED'} (no totals printed)")
            bad += run.returncode != 0
            if run.returncode != 0:
                print(text[-600:])
    print("\nAll good." if not bad else f"\n{bad} test file(s) failed.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
