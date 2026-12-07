#!/usr/bin/env python3
"""One-command link check for the laptop-link skill (stdlib only).

Runs tools/desk.py doctor + core.desk_watchdog check from any 0fuye clone
and prints a one-screen verdict. Exit 0 = linked and alive, 1 = down with
jobs waiting, 2 = this clone cannot even read the loop.
"""

import argparse
import json
import subprocess
import sys


def run(cmd, cwd):
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=180)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=".", help="0fuye clone (pinned branch)")
    args = parser.parse_args()
    code, out = run([sys.executable, "tools/desk.py", "doctor"], args.repo)
    try:
        doc = json.loads(out[out.index("{"):])
    except ValueError:
        print("LINK DOWN: doctor produced no JSON "
              "(is this a 0fuye clone on the pinned branch?)")
        return 2
    print("host=%s branch=%s alive=%s signal=%s"
          % (doc.get("desk"), doc.get("desk_branch"),
             doc.get("alive"), doc.get("liveness_signal")))
    print("heartbeat=%sm worker_report=%sm desk_commit=%sm tip=%sm"
          % (doc.get("heartbeat_age_minutes"), doc.get("worker_report_age_minutes"),
             doc.get("desk_commit_age_minutes"), doc.get("branch_tip_age_minutes")))
    if doc.get("alive"):
        print("LINK UP: queue with `python tools/desk.py run ping --timeout 300`")
        return 0
    _, watchdog_out = run([sys.executable, "-m", "core.desk_watchdog", "check"], args.repo)
    unanswered = [line.strip() for line in watchdog_out.splitlines()
                  if "unanswered" in line and not line.startswith("desk ")]
    print("LINK DOWN: %d unanswered job(s) waiting; see references/runbook.md"
          % len(unanswered))
    for line in unanswered[:5]:
        print("  " + line)
    return 1


if __name__ == "__main__":
    sys.exit(main())
