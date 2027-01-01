"""Orchestrator: fetch data (yahoo | csv), compute signals, write report.

Usage:
    python engine/run.py --mode yahoo   # live download (needs network)
    python engine/run.py --mode csv            # read data_cache/*.csv
"""

from __future__ import annotations

import argparse
import os
import sys

import pandas as pd

import paths
import tsmom
import report as report_mod


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["yahoo", "csv"], default="yahoo")
    ap.add_argument("--start", default="2005-01-01")
    ap.add_argument("--vol-target", type=float, default=tsmom.VOL_TARGET)
    ap.add_argument("--tbill", type=float, default=0.04,
                    help="annual T-bill rate used for ETF/index excess returns")
    ap.add_argument("--month-end", action="store_true",
                    help="use prices only up to the last completed month-end (the monthly "
                         "rebalance signal); without it, signals are as of the latest price")
    ap.add_argument("--out", default=paths.SIGNALS)
    args = ap.parse_args()

    ins = tsmom.load_instruments()
    if args.mode == "yahoo":
        # signal universe + any execution-only proxies named in contract_specs.csv
        tickers = list(ins["ticker"])
        spec_path = paths.CONTRACT_SPECS
        if os.path.exists(spec_path):
            specs = pd.read_csv(spec_path)
            specs = specs[specs["exec_type"] != "fx"]     # FX forwards have no Yahoo ticker
            extra = sorted(set(specs["exec_ticker"].dropna()) - set(tickers))
            if extra:
                print(f"also fetching execution proxies: {', '.join(extra)}")
                tickers += extra
        px = tsmom.fetch_yahoo(tickers, start=args.start)
        # persist for offline reuse
        cache = paths.DATA_CACHE
        os.makedirs(cache, exist_ok=True)
        # A transient Yahoo failure returns an empty or truncated series. Writing that over
        # a good cache destroys history that cannot be recovered, so the cache is only
        # replaced when the download is at least as complete as what we already hold.
        for c in px.columns:
            safe = ("IDX_" + c[1:]) if c.startswith("^") else c.replace("=", "_")
            path = os.path.join(cache, f"{safe}.csv")
            new = px[c].dropna()
            n_old = 0
            if os.path.exists(path):
                with open(path) as fh:                    # row count without parsing
                    n_old = max(sum(1 for _ in fh) - 1, 0)
            if len(new) == 0:
                print(f"WARNING: {c} downloaded empty — keeping {n_old} cached rows",
                      file=sys.stderr)
                continue
            if n_old and len(new) < n_old * 0.9:
                print(f"WARNING: {c} downloaded {len(new)} rows vs {n_old} cached — "
                      f"keeping the cache", file=sys.stderr)
                continue
            new.rename("Close").to_csv(path)
        px_all = px
        # exec proxies are cached for pricing only — keep signals on the universe
        px = px[[c for c in px.columns if c in set(ins["ticker"])]]
    else:
        px = px_all = tsmom.load_csv_cache()
        keep = [c for c in px.columns if c in set(ins["ticker"])]
        missing = sorted(set(ins["ticker"]) - set(keep))
        if missing:
            print(f"note: no data for {len(missing)} instruments: {', '.join(missing)}",
                  file=sys.stderr)
        px = px[keep]

    if args.month_end:
        cutoff = pd.Timestamp.today().normalize().replace(day=1) - pd.Timedelta(days=1)
        px, px_all = px.loc[:cutoff], px_all.loc[:cutoff]

    r = tsmom.excess_returns(px, ins, args.tbill)
    snap = tsmom.current_snapshot(px, ins, args.tbill, args.vol_target, returns=r)
    bt = tsmom.backtest(r, vol_target=args.vol_target)
    bt_stats = {k: {kk: vv for kk, vv in v.items()
                    if kk not in ("monthly_returns", "instrument_returns")}
                for k, v in bt.items()}

    asof = str(tsmom.last_session(px).date())
    prior = [p for p in report_mod.list_signals(args.out) if report_mod.asof_of(p) < asof]
    prev = report_mod.read_signals(prior[-1]) if prior else None
    prev_asof = report_mod.asof_of(prior[-1]) if prior else None

    path = report_mod.render(snap, bt_stats, prev, args.out, asof, prev_asof, args.vol_target)
    print(f"signals: {path}")

    # rebuild the interactive tools — one data file drives both hosted pages, which
    # recompute signals, weights, risk and orders live for any parameter setting
    try:
        import build_console
        # same prices (incl. execution proxies for order pricing) and returns — no reload
        if args.tbill == build_console.TBILL:
            build_console.main(px=px_all, ins=ins, r=r)
        else:
            build_console.main(px=px_all, ins=ins)
    except Exception as e:
        print(f"console build skipped: {e}", file=sys.stderr)

    for k in sorted(bt_stats):
        st = bt_stats[k]
        print(f"  {k:>2}m backtest: Sharpe {st['sharpe']:.2f}, ann vol {st['ann_vol']:.1%}, "
              f"{st['n_months']} months")


if __name__ == "__main__":
    main()
