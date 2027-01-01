"""Portfolio implementation: convert the report's weights into dollar targets and orders.

Takes the latest signals_<date>.xlsx from reports/signals/ (portfolio weights as share of NAV),
the latest prices from data_cache/, and config/contract_specs.csv, and
produces per-instrument dollar notionals, futures contract counts, and ETF share
counts for an adjustable portfolio size.

Usage:
    python tools/implement.py --nav 1000000
    python tools/implement.py --nav 250000 --micros     # micro contracts where listed
    python tools/implement.py --nav 2e6 --scale 0.5     # halve all weights (20% unit vol)

Output: reports/implementation/implementation_<date>.xlsx — a Summary sheet (target vs filled
exposure, zero-fills, lumpy contracts) and an Orders sheet with one row per instrument.
"""

from __future__ import annotations

import argparse
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "engine"))
import paths  # noqa: E402
import tsmom  # noqa: E402
import workbook as xl  # noqa: E402
import report  # noqa: E402


def latest_signals(reports_dir):
    files = report.list_signals(reports_dir)
    if not files:
        raise FileNotFoundError("no signals_*.xlsx in reports/signals/ — run engine/update.py first")
    return files[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nav", type=float, default=1_000_000,
                    help="portfolio size in dollars (default 1,000,000)")
    ap.add_argument("--scale", type=float, default=1.0,
                    help="multiply all weights (e.g. 0.5 = half the paper's 40%% unit vol)")
    ap.add_argument("--micros", action="store_true",
                    help="use micro contracts where a micro spec exists")
    ap.add_argument("--signals", default=None, help="path to a signals_<date>.xlsx (default: latest)")
    args = ap.parse_args()

    sig_path = args.signals or latest_signals(paths.SIGNALS)
    asof = report.asof_of(sig_path)
    sig = report.read_signals(sig_path)
    specs = pd.read_csv(paths.CONTRACT_SPECS).set_index("ticker")
    px = tsmom.load_csv_cache()
    last_px = {c: float(px[c].dropna().iloc[-1]) for c in px.columns if px[c].notna().any()}

    rows, skipped = [], []
    for _, r in sig.iterrows():
        t, w = r["ticker"], r.get("portfolio_weight", np.nan)
        if pd.isna(w) or bool(r.get("stale", False)):
            skipped.append(f"{r['name']} ({'stale price' if bool(r.get('stale', False)) else 'no weight'})")
            continue
        w *= args.scale
        target = w * args.nav
        sp = specs.loc[t] if t in specs.index else None
        exec_t = str(sp["exec_ticker"]) if sp is not None and isinstance(sp.get("exec_ticker"), str) else t
        price = last_px.get(exec_t, last_px.get(t, np.nan))
        row = {"name": r["name"], "asset_class": r["asset_class"], "ticker": t,
               "exec_ticker": exec_t,
               "signal": "LONG" if r["sig_12m"] > 0 else "SHORT",
               "weight": round(w, 4), "target_usd": round(target, 0)}
        if sp is None or sp["exec_type"] == "index" or pd.isna(price):
            row.update({"instrument": f"no price for {exec_t}",
                        "unit_usd": np.nan, "qty_exact": np.nan, "qty": np.nan,
                        "filled_usd": np.nan, "gap_usd": np.nan})
        elif sp["exec_type"] == "fx":
            # FX forwards trade in arbitrary notional — no contract rounding
            row.update({"instrument": f"{exec_t} forward notional",
                        "unit_usd": 1.0, "qty_exact": round(target, 0), "qty": round(target, 0),
                        "filled_usd": round(target, 0), "gap_usd": 0.0})
        elif sp["exec_type"] == "etf":
            shares = int(round(target / price))
            filled = shares * price
            row.update({"instrument": f"{exec_t} shares @ {price:,.2f}",
                        "unit_usd": round(price, 2),
                        "qty_exact": round(target / price, 1), "qty": shares,
                        "filled_usd": round(filled, 0), "gap_usd": round(filled - target, 0)})
        else:
            mult = float(sp["multiplier"]); label = exec_t
            if args.micros and isinstance(sp["micro_symbol"], str) and sp["micro_symbol"]:
                mult = float(sp["micro_multiplier"]); label = sp["micro_symbol"]
            unit = price * float(sp["price_factor"]) * mult
            n_exact = target / unit
            n = int(round(n_exact))
            filled = n * unit
            row.update({"instrument": f"{label} x {n:+d} (1 = ${unit:,.0f})",
                        "unit_usd": round(unit, 0),
                        "qty_exact": round(n_exact, 2), "qty": n,
                        "filled_usd": round(filled, 0), "gap_usd": round(filled - target, 0)})
        rows.append(row)

    out = pd.DataFrame(rows).sort_values(["asset_class", "name"])

    # ---- summary ----
    filled = out.dropna(subset=["filled_usd"])
    tgt_gross = out["target_usd"].abs().sum()
    tgt_net = out["target_usd"].sum()
    fil_gross = filled["filled_usd"].abs().sum()
    fil_net = filled["filled_usd"].sum()
    zeroed = filled[(filled["qty"] == 0) & (filled["target_usd"].abs() > 0)]
    overshoot = filled[filled["gap_usd"].abs() > 0.5 * filled["target_usd"].abs().clip(lower=1)]
    notional_only = out[out["filled_usd"].isna()]

    def order_text(r):
        if pd.isna(r.get("qty")):
            return r["instrument"]                         # no execution price available
        if "forward notional" in str(r["instrument"]):
            return f"{r['exec_ticker']} {r['qty']:+,.0f} USD forward"
        if " shares @" in str(r["instrument"]):
            return f"{int(r['qty']):+,d} {r['exec_ticker']} shares"
        return r["instrument"].split(" (")[0]              # e.g. "ES=F x -1" / "MES x +2"

    out["order"] = out.apply(order_text, axis=1)
    out["flag"] = ""
    out.loc[out.index.isin(overshoot.index), "flag"] = "lumpy: fill misses target by >50%"
    out.loc[out.index.isin(zeroed.index), "flag"] = "rounds to zero contracts"
    out.loc[out.index.isin(notional_only.index), "flag"] = "no execution price"

    wb, ws = xl.new(f"Implementation — {asof}")
    nxt = xl.pairs(ws, [
        ("NAV", args.nav, xl.USD),
        ("Weight scale", args.scale, "0.00"),
        ("Contracts", "micro where listed" if args.micros else "standard"),
        ("Target net", tgt_net, xl.SIGNED_USD), ("Target net (x NAV)", tgt_net / args.nav, xl.MULT),
        ("Target gross", tgt_gross, xl.USD), ("Target gross (x NAV)", tgt_gross / args.nav, '0.00"x"'),
        ("Filled net", fil_net, xl.SIGNED_USD), ("Filled net (x NAV)", fil_net / args.nav, xl.MULT),
        ("Filled gross", fil_gross, xl.USD), ("Filled gross (x NAV)", fil_gross / args.nav, '0.00"x"'),
        ("Total rounding gap", filled["gap_usd"].abs().sum(), xl.USD),
        ("Instruments with orders", len(filled), "0"),
        ("Round to zero contracts", len(zeroed), "0"),
        ("Lumpy (fill misses by >50%)", len(overshoot), "0"),
    ])
    issues = []
    if len(zeroed):
        issues.append("Round to zero contracts (target under half a contract): "
                      + ", ".join(zeroed["name"]) + ". Use --micros, a larger NAV, or accept the omission.")
    if len(notional_only):
        issues.append("No cached execution price — trade via a listed ETF proxy: "
                      + ", ".join(notional_only["name"]) + ".")
    if skipped:
        issues.append("Skipped (stale or no weight): " + ", ".join(skipped) + ".")
    if issues:
        nxt = xl.note(ws, nxt + 1, "Check before trading", "\n".join(issues), height=90)
    xl.note(ws, nxt if issues else nxt + 1, "Note",
            "Futures margin typically runs ~5-20% of gross notional (paper, footnote 8) — check "
            "your broker's requirements. Orders are month-end targets, not advice.", height=35)

    xl.table(wb.create_sheet("Orders"), out.to_dict("records"), [
        ("Instrument", "name", 24, None), ("Asset class", "asset_class", 12, None),
        ("Signal", "signal", 8, None), ("Weight", "weight", 10, xl.MULT),
        ("Target $", "target_usd", 14, xl.SIGNED_USD), ("Order", "order", 26, None),
        ("Exec ticker", "exec_ticker", 12, None), ("Qty", "qty", 11, "+#,##0;-#,##0;0"),
        ("Qty (exact)", "qty_exact", 12, "+#,##0.00;-#,##0.00;0"),
        ("Unit $", "unit_usd", 12, xl.USD), ("Filled $", "filled_usd", 14, xl.SIGNED_USD),
        ("Gap $", "gap_usd", 12, xl.SIGNED_USD), ("Flag", "flag", 32, None),
    ], fill=lambda r: xl.RED if r["flag"] in ("rounds to zero contracts", "no execution price")
       else xl.AMBER if r["flag"] else None)

    paths.ensure(paths.IMPLEMENTATION_OUT)
    path = os.path.join(paths.IMPLEMENTATION_OUT, f"implementation_{asof}.xlsx")
    wb.save(path)
    print(f"workbook: {path}")
    print(f"NAV ${args.nav:,.0f} → target gross {tgt_gross/args.nav:.2f}x, "
          f"filled gross {fil_gross/args.nav:.2f}x, "
          f"{len(zeroed)} zero-fills{' (try --micros)' if len(zeroed) and not args.micros else ''}")


if __name__ == "__main__":
    main()
