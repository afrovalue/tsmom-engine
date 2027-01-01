"""The signal report: one Excel workbook per run date, reports/signals/signals_<date>.xlsx.

    Summary  headline settings, live count, net/gross, book by asset class, 12-month flips
             since the previous run, backtest fingerprint
    Signals  one row per instrument — 3/6/12m direction, agreement, 12m return, strength,
             ex-ante vol, unit and portfolio weight. Values are stored unrounded (the number
             formats only change how they display), so the sheet is also the machine-readable
             record: read_signals() returns it as the same DataFrame current_snapshot produced.
"""

from __future__ import annotations

import glob
import os

import pandas as pd

import tsmom
import workbook as xl

SIG = '"LONG";"SHORT";"FLAT"'          # stores +1/-1/0, displays the word
COLUMNS = [  # header, snapshot column, width, number format
    ("Instrument", "name", 24, None), ("Asset class", "asset_class", 12, None),
    ("Ticker", "ticker", 11, None),
    ("3m", "sig_3m", 8, SIG), ("6m", "sig_6m", 8, SIG), ("12m", "sig_12m", 8, SIG),
    ("Agree (of 2)", "agreement", 12, "0"),
    ("12m return", "ret_12m", 11, "+0.0%;-0.0%;0.0%"),
    ("Strength", "strength_z", 10, '+0.00"σ";-0.00"σ";0.00"σ"'),
    ("Weak", "weak", 7, None),
    ("Ex-ante vol", "exante_vol", 11, "0.0%"),
    ("Unit weight", "unit_weight", 12, '+0.00"x";-0.00"x";0"x"'),
    ("Portfolio weight", "portfolio_weight", 15, xl.MULT),
    ("Stale", "stale", 7, None),
]


def path_for(out_dir: str, asof: str) -> str:
    return os.path.join(out_dir, f"signals_{asof}.xlsx")


def list_signals(out_dir: str) -> list[str]:
    """Every signals workbook, oldest first (ISO dates sort correctly as text)."""
    return sorted(glob.glob(os.path.join(out_dir, "signals_*.xlsx")))


def asof_of(path: str) -> str:
    return os.path.basename(path)[len("signals_"):-len(".xlsx")]


def read_signals(path: str) -> pd.DataFrame:
    df = pd.read_excel(path, sheet_name="Signals")
    return df.rename(columns={h: k for h, k, _, _ in COLUMNS})


def flips(snap: pd.DataFrame, prev: pd.DataFrame | None) -> list[dict]:
    if prev is None:
        return []
    p = prev.set_index("ticker")["sig_12m"]
    out = []
    for _, r in snap.iterrows():
        was = p.get(r["ticker"])
        if pd.notna(was) and pd.notna(r["sig_12m"]) and was != r["sig_12m"]:
            out.append({"name": r["name"], "from": float(was), "to": float(r["sig_12m"])})
    return out


def render(snap: pd.DataFrame, backtest_stats: dict | None = None,
           prev_snap: pd.DataFrame | None = None, out_dir: str = "reports",
           asof: str = "", prev_asof: str | None = None,
           vol_target: float = tsmom.VOL_TARGET) -> str:
    os.makedirs(out_dir, exist_ok=True)
    live = snap.dropna(subset=["portfolio_weight"])
    wb, ws = xl.new(f"TSMOM signals — {asof}")

    row = xl.pairs(ws, [
        ("Headline signal", "12-month time series momentum (MOP Eq. 5)"),
        ("Vol target per instrument", vol_target, "0%"),
        ("Leverage cap per instrument", tsmom.MAX_UNIT_LEV, '0.0"x"'),
        ("Live instruments", f"{len(live)} of {len(snap)}"),
        ("Long / short", f"{int((live.sig_12m > 0).sum())} / {int((live.sig_12m < 0).sum())}"),
        ("Net exposure (x NAV)", float(live.portfolio_weight.sum()), xl.MULT),
        ("Gross exposure (x NAV)", float(live.portfolio_weight.abs().sum()), '0.00"x"'),
        ("Weak signals (|strength| < 0.5σ)", int(live["weak"].sum()), "0"),
        ("Stale prices (excluded)", int(snap["stale"].sum()), "0"),
    ]) + 1

    by_class = [{"ac": ac, "l": int((g.sig_12m > 0).sum()), "s": int((g.sig_12m < 0).sum()),
                 "n": float(g.portfolio_weight.sum())} for ac, g in live.groupby("asset_class")]
    xl.table(ws, by_class, [("Book by asset class", "ac", None, None), ("Long", "l", None, "0"),
                            ("Short", "s", None, "0"), ("Net weight", "n", None, xl.MULT)],
             start=row, freeze=False)
    row += len(by_class) + 2

    fl = flips(snap, prev_snap)
    since = f" since {prev_asof}" if prev_asof else ""
    if fl:
        xl.table(ws, fl, [(f"12m flips{since}", "name", None, None), ("From", "from", None, SIG),
                          ("To", "to", None, SIG)], start=row, freeze=False)
        row += len(fl) + 2
    else:
        ws.cell(row, 1, f"No 12-month flips{since}." if prev_snap is not None
                else "No previous run to compare.").font = xl.BOLD
        row += 2

    if backtest_stats:
        bt = [{"k": f"{k}m", **backtest_stats[k]} for k in sorted(backtest_stats)]
        xl.table(ws, bt, [("Backtest fingerprint", "k", None, None),
                          ("Ann. return", "ann_return", None, "+0.0%;-0.0%"),
                          ("Ann. vol", "ann_vol", None, "0.0%"), ("Sharpe", "sharpe", None, "0.00"),
                          ("Hit rate", "hit_rate", None, "0%"), ("Months", "n_months", None, "0")],
                 start=row, freeze=False)
        row += len(bt) + 2

    xl.note(ws, row, "Reading it",
            "Strength is the trailing 12-month return in standard deviations of that move, "
            "r / (sigma * sqrt(k/12)); |z| < 0.5 is a coin-flip signal (amber rows). Stale "
            "instruments (price older than 7 days) are excluded from weights (red rows). "
            "Signals, not investment advice.", width_cols=6, height=60)

    recs = snap.sort_values(["asset_class", "name"]).to_dict("records")
    xl.table(wb.create_sheet("Signals"), recs, COLUMNS,
             fill=lambda r: xl.RED if r.get("stale") else xl.AMBER if r.get("weak") else None)

    path = path_for(out_dir, asof)
    wb.save(path)
    return path
