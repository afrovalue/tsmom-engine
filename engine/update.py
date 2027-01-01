"""One update job, shared by the dashboard's Update button and the scheduled run.

Downloads fresh prices (run.py --mode yahoo), regenerates signals, weights, the report and
the interactive pages, then runs the adversarial audit against the new cache. Progress and
the outcome go to reports/logs/last_run.json (read by the dashboard) and the full output is
appended to reports/logs/update.log.

A lock file makes the job single-flight: if the schedule fires while a manual update is
running (or vice versa) the second one exits immediately instead of racing on the cache.

Usage:
    python engine/update.py                    # manual run
    python engine/update.py --source schedule  # what launchd calls
    python engine/update.py --mode csv         # rebuild from the cache, no download
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402
import report  # noqa: E402

STATUS = os.path.join(paths.LOGS, "last_run.json")
LOG = os.path.join(paths.LOGS, "update.log")
LOCK = os.path.join(paths.LOGS, ".update.lock")


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def read_status() -> dict:
    try:
        with open(STATUS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_status(st: dict) -> None:
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
    os.replace(tmp, STATUS)                       # atomic: the dashboard never reads half


def is_running() -> bool:
    """True if another process holds the update lock."""
    paths.ensure(paths.LOGS)
    with open(LOCK, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fh, fcntl.LOCK_UN)
    return False


def _step(cmd: list[str], log, label: str) -> tuple[int, str]:
    log.write(f"\n--- {label}: {' '.join(cmd)}\n")
    log.flush()
    p = subprocess.run(cmd, cwd=paths.ROOT, capture_output=True, text=True)
    out = p.stdout + p.stderr
    log.write(out)
    log.flush()
    return p.returncode, out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["yahoo", "csv"], default="yahoo")
    ap.add_argument("--source", default="manual", help="manual | schedule (for the log)")
    ap.add_argument("--month-end", action="store_true",
                    help="signals at the last completed month-end (the monthly schedule)")
    ap.add_argument("--skip-audit", action="store_true")
    args = ap.parse_args()

    paths.ensure(paths.LOGS)
    lock = open(LOCK, "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("an update is already running — exiting", file=sys.stderr)
        return 3

    prev = read_status()
    st = {"state": "running", "source": args.source, "mode": args.mode,
          "started": now(), "pid": os.getpid(),
          "last_success": prev.get("last_success"), "asof": prev.get("asof")}
    write_status(st)
    t0 = time.time()

    with open(LOG, "a") as log:
        log.write(f"\n===== {st['started']}  update ({args.source}, {args.mode}) =====\n")
        code, out = _step([sys.executable, os.path.join(paths.ENGINE, "run.py"), "--mode", args.mode]
                          + (["--month-end"] if args.month_end else []), log, "engine")
        ok = code == 0
        audit = None
        if ok and not args.skip_audit:
            acode, aout = _step([sys.executable, os.path.join(paths.ROOT, "tests", "audit.py")], log, "audit")
            m = re.search(r"(\d+)/(\d+) checks passed", aout)
            audit = {"ok": acode == 0, "summary": m.group(0) if m else f"exit {acode}",
                     "failures": [ln.strip() for ln in aout.splitlines() if "[FAIL]" in ln]}

        m = re.search(r"^signals: (.+)$", out, re.M)
        asof = report.asof_of(m.group(1)) if m else None
        warnings = [ln.strip() for ln in out.splitlines() if ln.startswith("WARNING")]
        st.update({
            "state": "ok" if ok else "error",
            "finished": now(),
            "duration_s": round(time.time() - t0, 1),
            "asof": asof if ok else st["asof"],
            "audit": audit,
            "warnings": warnings,
            "error": None if ok else (out.strip().splitlines() or ["unknown error"])[-1],
        })
        if ok:
            st["last_success"] = st["finished"]
        st.pop("pid", None)
        write_status(st)
        log.write(f"===== finished: {st['state']} in {st['duration_s']}s, as of {st['asof']} =====\n")

    print(json.dumps(st, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
