"""Local dashboard for the TSMOM engine — stdlib only, no extra dependencies.

    python app/server.py              # serve on http://127.0.0.1:8769
    python app/server.py --open       # ...and open it in the browser
    ./start.command            # double-clickable: start in the background if needed, then open

Routes
    GET  /                    dashboard (app/dashboard.html)
    GET  /api/state           latest signals, portfolio summary, run status, schedule
    POST /api/update          start update.py in the background (409 if one is running)
    GET  /pages/<file>        console.html, backtest.html (rebuilt by every update)
    GET  /signals/<file>      dated markdown reports and signals CSVs
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.join(HERE, "dashboard.html")
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "engine"))
import paths  # noqa: E402
import scheduler  # noqa: E402
import report  # noqa: E402
import update  # noqa: E402

HOST, PORT = "127.0.0.1", 8769
SERVABLE = {".html": "text/html; charset=utf-8",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

_cache: dict = {}


def _clean(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if hasattr(v, "item"):                       # numpy scalar
        return _clean(v.item())
    return v


def _signals(path: str) -> pd.DataFrame:
    """Parse a signals workbook once per file version (the dashboard polls)."""
    key = (path, os.path.getmtime(path))
    if key not in _cache:
        _cache[key] = report.read_signals(path)
    return _cache[key]


def last_month_end(today: dt.date) -> dt.date:
    return today.replace(day=1) - dt.timedelta(days=1)


def state() -> dict:
    files = report.list_signals(paths.SIGNALS)
    out: dict = {"asof": None, "rows": [], "flips": [], "summary": None}
    status = update.read_status()
    running = update.is_running()
    if status.get("state") == "running" and not running:
        status["state"] = "error"
        status["error"] = "update process exited unexpectedly — see reports/logs/update.log"
    out["status"], out["running"] = status, running

    if files:
        cur = _signals(files[-1])
        asof = report.asof_of(files[-1])
        out["asof"] = asof
        out["workbook"] = os.path.basename(files[-1])
        out["rows"] = [{k: _clean(v) for k, v in r.items()} for r in cur.to_dict("records")]

        live = cur.dropna(subset=["portfolio_weight"])
        by_class = []
        for ac, g in live.groupby("asset_class"):
            by_class.append({"asset_class": ac, "long": int((g.sig_12m > 0).sum()),
                             "short": int((g.sig_12m < 0).sum()),
                             "net": float(g.portfolio_weight.sum()),
                             "gross": float(g.portfolio_weight.abs().sum())})
        out["summary"] = {"live": len(live), "total": len(cur),
                          "net": float(live.portfolio_weight.sum()),
                          "gross": float(live.portfolio_weight.abs().sum()),
                          "long": int((live.sig_12m > 0).sum()),
                          "short": int((live.sig_12m < 0).sum()),
                          "weak": int(live.weak.sum()) if "weak" in live else 0,
                          "stale": int(cur.stale.sum()) if "stale" in cur else 0,
                          "by_class": by_class}

        if len(files) > 1:
            out["prev_asof"] = report.asof_of(files[-2])
            out["flips"] = report.flips(cur, _signals(files[-2]))

        # Signals are month-end: data is behind if it predates the last completed month-end
        ome = last_month_end(dt.date.today())
        out["data_behind"] = dt.date.fromisoformat(asof) < ome - dt.timedelta(days=3)
        out["expected_asof"] = str(ome)

    if "sched" not in _cache or _cache["sched_t"] < dt.datetime.now() - dt.timedelta(seconds=30):
        _cache["sched"], _cache["sched_t"] = scheduler.describe(scheduler.load()), dt.datetime.now()
    out["schedule"] = _cache["sched"]
    out["has_console"] = os.path.exists(os.path.join(paths.PAGES, "console.html"))
    out["has_backtest"] = os.path.exists(os.path.join(paths.PAGES, "backtest.html"))
    try:
        with open(update.LOG) as f:
            out["log"] = f.readlines()[-60:]
    except OSError:
        out["log"] = []
    return out


def start_update() -> tuple[int, dict]:
    if update.is_running():
        return 409, {"error": "an update is already running"}
    subprocess.Popen([sys.executable, os.path.join(paths.ENGINE, "update.py"), "--source", "manual"],
                     cwd=paths.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)       # survives a server restart
    return 202, {"started": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):            # quiet: the dashboard polls
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, default=str).encode(), "application/json")

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            with open(DASH, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._json(200, state())
        for prefix, folder in (("/pages/", paths.PAGES), ("/signals/", paths.SIGNALS)):
            if path.startswith(prefix):
                name = os.path.basename(path)          # no directory traversal
                fp = os.path.join(folder, name)
                ext = os.path.splitext(name)[1]
                if ext in SERVABLE and os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        return self._send(200, f.read(), SERVABLE[ext])
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if urlparse(self.path).path == "/api/update":
            # same-origin guard: only the dashboard itself may trigger a download
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"):
                return self._json(403, {"error": "forbidden origin"})
            return self._json(*start_update())
        self._send(404, b"not found", "text/plain")


def main() -> None:
    global PORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--open", action="store_true", help="open the dashboard in the browser")
    a = ap.parse_args()
    PORT = a.port
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    print(f"TSMOM dashboard on {url}  (Ctrl-C to stop)")
    if a.open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
