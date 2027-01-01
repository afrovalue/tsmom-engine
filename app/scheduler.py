"""Install / remove the scheduled update as a macOS launchd agent.

launchd rather than cron: cron silently skips a run if the Mac is asleep at the scheduled
minute (the old `0 8 1 * *` job missed November that way), whereas launchd runs a missed
StartCalendarInterval job as soon as the machine wakes.

    python app/scheduler.py install                # monthly, 1st at 08:00 (month-end signal)
    python app/scheduler.py install --cadence weekdays --hour 18
    python app/scheduler.py status
    python app/scheduler.py uninstall

`install` also removes the old crontab line for run.py so the job cannot run twice.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import plistlib
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine"))
import paths  # noqa: E402

LABEL = "com.tsmom.update"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
CRON_MARK = "run.py --mode"                       # the pre-launchd cron job


def intervals(cadence: str, hour: int, minute: int) -> list[dict]:
    if cadence == "monthly":
        return [{"Day": 1, "Hour": hour, "Minute": minute}]
    if cadence == "weekly":
        return [{"Weekday": 1, "Hour": hour, "Minute": minute}]          # Mondays
    if cadence == "weekdays":
        return [{"Weekday": d, "Hour": hour, "Minute": minute} for d in range(1, 6)]
    if cadence == "daily":
        return [{"Hour": hour, "Minute": minute}]
    raise ValueError(cadence)


def load() -> dict | None:
    try:
        with open(PLIST, "rb") as f:
            return plistlib.load(f)
    except (OSError, plistlib.InvalidFileException):
        return None


def describe(pl: dict | None) -> dict:
    """Human summary + next run time, for the CLI and the dashboard."""
    if not pl:
        return {"installed": False, "cron": cron_line() is not None}
    iv = pl.get("StartCalendarInterval", [])
    iv = [iv] if isinstance(iv, dict) else iv
    cadence = pl.get("TSMOMCadence", "custom")
    h, m = iv[0].get("Hour", 0), iv[0].get("Minute", 0)
    text = {"monthly": "1st of each month", "weekly": "every Monday",
            "weekdays": "every weekday", "daily": "every day"}.get(cadence, cadence)
    return {"installed": True, "cadence": cadence, "text": f"{text} at {h:02d}:{m:02d}",
            "next": next_run(iv), "cron": cron_line() is not None}


def next_run(iv: list[dict], start: dt.datetime | None = None) -> str | None:
    t = (start or dt.datetime.now()).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    for _ in range(60 * 24 * 32):                # minute scan over ~a month, cheap enough
        for d in iv:
            if (d.get("Minute", t.minute) == t.minute and d.get("Hour", t.hour) == t.hour
                    and d.get("Day", t.day) == t.day
                    and d.get("Weekday", t.isoweekday() % 7) == t.isoweekday() % 7):
                return t.isoformat(timespec="minutes")
        t += dt.timedelta(minutes=1)
    return None


def cron_line() -> str | None:
    p = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    for ln in p.stdout.splitlines():
        if CRON_MARK in ln and not ln.lstrip().startswith("#"):
            return ln
    return None


def remove_cron() -> None:
    line = cron_line()
    if not line:
        return
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    new = "".join(ln + "\n" for ln in cur.splitlines() if ln != line)
    subprocess.run(["crontab", "-"], input=new, text=True, check=True)
    print(f"removed old cron job:\n  {line}")


def launchctl(*args: str) -> None:
    subprocess.run(["launchctl", *args], capture_output=True)


def install(cadence: str, hour: int, minute: int) -> None:
    paths.ensure(os.path.dirname(PLIST), paths.LOGS)
    pl = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, os.path.join(paths.ENGINE, "update.py"),
                             "--source", "schedule"]
                            # the 1st can already have prices; the rebalance signal is month-end
                            + (["--month-end"] if cadence == "monthly" else []),
        "WorkingDirectory": paths.ROOT,
        "StartCalendarInterval": intervals(cadence, hour, minute),
        "StandardOutPath": os.path.join(paths.LOGS, "schedule.out.log"),
        "StandardErrorPath": os.path.join(paths.LOGS, "schedule.out.log"),
        "TSMOMCadence": cadence,
    }
    uid = str(os.getuid())
    launchctl("bootout", f"gui/{uid}/{LABEL}")
    with open(PLIST, "wb") as f:
        plistlib.dump(pl, f)
    launchctl("bootstrap", f"gui/{uid}", PLIST)
    remove_cron()
    d = describe(pl)
    print(f"installed {LABEL}: {d['text']} (next: {d['next']})")


def uninstall() -> None:
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if os.path.exists(PLIST):
        os.remove(PLIST)
        print(f"removed {PLIST}")
    else:
        print("no scheduled update installed")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["install", "uninstall", "status"])
    ap.add_argument("--cadence", choices=["monthly", "weekly", "weekdays", "daily"],
                    default="monthly")
    ap.add_argument("--hour", type=int, default=8)
    ap.add_argument("--minute", type=int, default=0)
    a = ap.parse_args()
    if a.action == "install":
        install(a.cadence, a.hour, a.minute)
    elif a.action == "uninstall":
        uninstall()
    else:
        d = describe(load())
        print(f"launchd: {d['text']} — next {d['next']}" if d["installed"] else "launchd: not installed")
        print(f"old cron job: {'present' if d['cron'] else 'none'}")


if __name__ == "__main__":
    main()
