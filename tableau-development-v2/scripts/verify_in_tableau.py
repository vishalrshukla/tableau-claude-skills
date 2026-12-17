#!/usr/bin/env python3
"""Optional smoke test (Windows): open a workbook in the installed Tableau Desktop and read Tableau's own verdict.

Why: the bundled schema check is syntactic. Tableau applies a stricter, newer schema when it loads a workbook,
and it writes exactly what it disliked to its log. Opening the file is the only real proof it loads.

What it does:
  1. finds the newest installed Tableau Desktop and its log (My Tableau Repository/Logs/log.txt),
  2. refuses to run if Tableau is already open (it will not touch a session that may hold your work),
  3. launches Tableau on the workbook and watches the log for that process,
  4. reports LOADED or the load errors Tableau printed,
  5. closes only the Tableau process it started.

A Tableau window appears for a few seconds. Only run this with the user's OK.

Usage:
    python verify_in_tableau.py workbook.twbx [--timeout 150] [--tableau-exe PATH]
Exit code: 0 loaded, 1 Tableau reported errors or closed without opening it, 2 could not run or inconclusive.
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time

sys.dont_write_bytecode = True

from common import setup_console


def find_tableau_exe():
    cands = glob.glob(r"C:\Program Files\Tableau\Tableau 20*\bin\tableau.exe")
    return sorted(cands)[-1] if cands else None


def find_log():
    home = os.path.expanduser("~")
    cands = [os.path.join(home, d, "My Tableau Repository", "Logs", "log.txt")
             for d in ("Documents", os.path.join("OneDrive", "Documents"), "My Documents")]
    cands = [c for c in cands if os.path.isdir(os.path.dirname(c))]
    if not cands:
        return None
    existing = [c for c in cands if os.path.isfile(c)]
    return max(existing, key=os.path.getmtime) if existing else cands[0]


def tableau_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq tableau.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    return "tableau.exe" in out.lower()


def read_events(log_path, pid):
    events = []
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if f'"pid":{pid},' not in line:
                    continue
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return events


def main():
    setup_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook", help=".twbx or .twb to open")
    ap.add_argument("--timeout", type=int, default=150, help="seconds to wait for Tableau's verdict (default 150)")
    ap.add_argument("--tableau-exe", help="path to tableau.exe (default: newest installed Tableau Desktop)")
    args = ap.parse_args()

    if os.name != "nt":
        print("This check needs Tableau Desktop on Windows.", file=sys.stderr)
        sys.exit(2)
    wb = os.path.abspath(args.workbook)
    exe = args.tableau_exe or find_tableau_exe()
    log = find_log()
    if not os.path.isfile(wb):
        print(f"Workbook not found: {wb}", file=sys.stderr); sys.exit(2)
    if not exe or not os.path.isfile(exe):
        print("No Tableau Desktop installation found under C:\\Program Files\\Tableau.", file=sys.stderr); sys.exit(2)
    if not log:
        print("Could not find Tableau's log folder (My Tableau Repository\\Logs).", file=sys.stderr); sys.exit(2)
    if tableau_running():
        print("Tableau is already running. Close it (or open the workbook yourself) so this check does not disturb an "
              "open session.", file=sys.stderr)
        sys.exit(2)

    name = os.path.splitext(os.path.basename(wb))[0]
    print(f"Opening {os.path.basename(wb)} in {os.path.basename(os.path.dirname(os.path.dirname(exe)))} ...")
    proc = subprocess.Popen([exe, wb])
    verdict, detail = "inconclusive", []
    started = time.time()
    try:
        deadline = started + args.timeout
        while time.time() < deadline:
            time.sleep(2)
            events = read_events(log, proc.pid)
            errs = [e for e in events if e.get("k") == "detailed-error-msg"]
            if errs:
                v = errs[-1].get("v", {})
                verdict = "errors"
                detail = [v.get("shortMessage", "Tableau reported errors while loading the workbook.")] + \
                         [d for d in (v.get("details") or [])][:1]
                break
            if any(e.get("k") == "end-workspace.open-workbook" and (e.get("ctx") or {}).get("wb") == name for e in events):
                verdict = "loaded"
                break
            if proc.poll() is not None:
                # A workbook that loads keeps Tableau open. Closing by itself means it gave up on the file.
                verdict = "closed"
                detail = [f"Tableau closed by itself {int(time.time() - started)}s after starting, without opening the workbook."]
                break
    finally:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)

    if verdict == "loaded":
        print("LOADED: Tableau opened the workbook without load errors.")
        sys.exit(0)
    if verdict == "closed":
        print("NOT LOADED: " + detail[0])
        print("  This is what Tableau does when it rejects a workbook. Its log has the details:", log)
        sys.exit(1)
    if verdict == "errors":
        print("TABLEAU REPORTED LOAD ERRORS:")
        lines = []
        for d in detail:
            lines += str(d).splitlines()
        for line in lines[:12]:
            print("  " + line)
        if len(lines) > 12:
            print(f"  ... {len(lines) - 12} more (see {log})")
        sys.exit(1)
    print("Inconclusive: Tableau gave no verdict in time. Check the log:", log)
    sys.exit(2)


if __name__ == "__main__":
    main()
