"""Screen the candidate universe for a $10M fund and regenerate the engine's config.

Downloads every candidate in config/candidates.csv, applies history / staleness / liquidity
screens, then writes:
    ../config/instruments.csv               the signal universe (passing names)
    ../config/contract_specs.csv            execution specs for the same names
    ../reports/universe/universe_screen.xlsx  what passed, what failed and why

Run on a machine with internet (the cloud sandbox cannot reach Yahoo):
    python tools/validate_universe.py
    python tools/validate_universe.py --nav 10000000 --min-years 4
Then re-run the engine:
    python run.py --mode yahoo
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

# A position can reach MAX_UNIT_LEV/N of NAV; we want it to be a modest slice of daily volume.
# 10% of one day's volume is workable for a MONTHLY-rebalanced book (entries can be worked
# over a day or two with limits); it would be far too aggressive for a daily trader.
MAX_ADV_SHARE = 0.10
START = "2005-01-01"

# Yahoo's Volume field for continuous futures (`XX=F`) reports the front-month quote only and
# is frequently partial or absent — measured values like Cotton $1.0M/day or Silver $20M/day
# are demonstrably wrong by orders of magnitude, and Platinum/Palladium return nothing at all.
# Screening futures on that field measures noise, not liquidity, so futures use a curated tier
# from `candidates.csv` instead. ETF volume on Yahoo IS reliable and is screened as measured.
TIER_FLOOR_USD = {          # approximate daily notional traded, order of magnitude
    "deep": 1_000_000_000,
    "moderate": 100_000_000,
    "thin": 20_000_000,
    "unrated": 20_000_000,
}


LIQUIDITY_NOTE = (
    "ETFs are screened on measured median 60-day dollar volume. Futures are not: Yahoo's "
    "volume field for continuous contracts reports only the front-month quote and is often "
    "partial or missing (Cotton at $1M/day, Silver at $20M/day, Platinum blank), so futures "
    "use the curated liquidity_tier in config/candidates.csv (deep / moderate / thin) with "
    "order-of-magnitude floors. FX spot is OTC and screened on history only, and its returns "
    "exclude the interest differential (material for TRY, BRL, ZAR). Set override to keep or "
    "drop in config/candidates.csv to force any decision.")


def write_workbook(res: pd.DataFrame, path: str, asof: str, nav: float, max_pos_usd: float,
                   n_names: int, min_adv: float) -> None:
    """Summary sheet (thresholds, counts, per-class tally) + one filterable row per candidate."""
    import workbook as xl

    wb, ws = xl.new(f"Universe screen — {asof}")
    nxt = xl.pairs(ws, [
        ("Fund NAV", nav, xl.USD),
        ("Names expected", n_names, "0"),
        ("Largest single position (5x cap / names)", max_pos_usd, xl.USD),
        (f"Min median daily $ volume (position < {MAX_ADV_SHARE:.0%} of ADV)", min_adv, xl.USD),
        ("Candidates screened", len(res), "0"),
        ("Passed", int((res["verdict"] == "PASS").sum()), "0"),
        ("Rejected", int((res["verdict"] == "FAIL").sum()), "0"),
        ("Passed but thin (expect slippage)", int(res["thin"].sum()), "0"),
    ])
    tally = [{"ac": ac, "p": int((g["verdict"] == "PASS").sum()),
              "f": int((g["verdict"] == "FAIL").sum()), "t": int(g["thin"].sum())}
             for ac, g in res.groupby("asset_class", sort=False)]
    xl.table(ws, tally, [("Asset class", "ac", None, None), ("Passed", "p", None, "0"),
                         ("Rejected", "f", 12, "0"), ("Thin", "t", 12, "0")],
             start=nxt + 1, freeze=False)
    xl.note(ws, nxt + len(tally) + 3, "How liquidity is judged", LIQUIDITY_NOTE, height=105)

    recs = res.assign(thin=res["thin"].map(lambda t: "yes" if t else "")).to_dict("records")
    xl.table(wb.create_sheet("Screen"), recs, [
        ("Instrument", "name", 24, None), ("Asset class", "asset_class", 12, None),
        ("Ticker", "ticker", 12, None), ("Type", "source_type", 10, None),
        ("Verdict", "verdict", 9, None), ("Thin", "thin", 7, None),
        ("Reason", "reason", 40, None), ("History (yrs)", "years", 13, "0.0"),
        ("Observations", "n_obs", 13, "#,##0"), ("Last price", "last", 12, "#,##0.####"),
        ("Median daily $ volume", "adv_usd", 20, xl.USD), ("Liquidity basis", "adv_basis", 16, None),
    ], fill=lambda r: xl.RED if r["verdict"] == "FAIL" else xl.AMBER if r["thin"] else None)
    wb.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nav", type=float, default=10_000_000)
    ap.add_argument("--min-years", type=float, default=4.0,
                    help="minimum price history required (needs 12m lookback + backtest)")
    ap.add_argument("--stale-days", type=int, default=7)
    ap.add_argument("--keep-failed", action="store_true",
                    help="write every candidate through, screens become warnings only")
    args = ap.parse_args()

    import yfinance as yf

    cand = pd.read_csv(paths.CANDIDATES)
    cand = cand[cand["source_type"] != "skip"].drop_duplicates(subset=["ticker"])
    tickers = sorted(set(cand["ticker"]))
    print(f"downloading {len(tickers)} candidates …")
    raw = yf.download(tickers, start=START, progress=False, auto_adjust=True,
                      group_by="column")
    px = raw["Close"] if "Close" in raw else raw
    vol = raw["Volume"] if "Volume" in raw else pd.DataFrame(index=px.index)

    # Yahoo fails intermittently on individual tickers. Treating that as "this market does
    # not exist" would silently delete a deep market (it dropped Gold once) — so anything the
    # download missed falls back to the cached history before it is judged.
    cache_dir = paths.DATA_CACHE
    recovered = []
    if os.path.isdir(cache_dir):
        for t in tickers:
            if t in px.columns and px[t].notna().sum() > 0:
                continue
            safe = ("IDX_" + t[1:]) if t.startswith("^") else t.replace("=", "_")
            f = os.path.join(cache_dir, safe + ".csv")
            if os.path.exists(f):
                try:
                    c = pd.read_csv(f)
                    c["Date"] = pd.to_datetime(c["Date"])
                    s = c.set_index("Date")["Close"].astype(float)
                    if len(s) > 0:
                        px[t] = s.reindex(px.index) if len(px.index) else s
                        recovered.append(t)
                except Exception:
                    pass
    if recovered:
        print(f"note: download failed for {len(recovered)} ticker(s), using cached history "
              f"instead of dropping them: {', '.join(recovered)}")

    # per-instrument budget: the largest single position this engine can ask for
    n_expected = max(len(cand), 1)
    max_pos_usd = args.nav * 5.0 / n_expected      # MAX_UNIT_LEV = 5x, equal-weighted
    min_adv = max_pos_usd / MAX_ADV_SHARE

    today = px.index[-1]
    rows = []
    for _, c in cand.iterrows():
        t = c["ticker"]
        s = px[t].dropna() if t in px.columns else pd.Series(dtype=float)
        rec = {"name": c["name"], "asset_class": c["asset_class"], "ticker": t,
               "source_type": c["source_type"], "n_obs": len(s)}
        if s.empty:
            rec.update({"verdict": "FAIL", "reason": "no data on Yahoo and none cached",
                        "years": 0, "last": None, "adv_usd": None})
            rows.append(rec); continue

        years = (s.index[-1] - s.index[0]).days / 365.25
        stale = (today - s.index[-1]).days
        last = float(s.iloc[-1])

        src = c["source_type"]
        tier = str(c.get("liquidity_tier") or "").strip()
        adv, adv_basis = None, "—"

        if src == "etf":                                   # Yahoo share volume is reliable here
            if t in vol.columns:
                v = vol[t].reindex(s.index).tail(60)
                if v.notna().sum() >= 20 and v.median() > 0:
                    adv, adv_basis = float(v.median()) * last, "measured"
        elif src == "futures":                             # curated tier, see note above
            adv, adv_basis = TIER_FLOOR_USD.get(tier or "unrated"), f"tier: {tier or 'unrated'}"

        reasons = []
        if years < args.min_years:
            reasons.append(f"only {years:.1f}y history")
        if stale > args.stale_days:
            reasons.append(f"stale {stale}d")
        if src == "fx_spot":
            pass                                           # OTC; no venue volume to measure
        elif adv is None:
            reasons.append("volume unavailable — review manually")
        elif adv < min_adv:
            reasons.append(f"ADV ${adv/1e6:.1f}M < ${min_adv/1e6:.1f}M needed")

        verdict = "PASS" if not reasons else "FAIL"
        override = str(c.get("override") or "").strip().lower()
        if override == "keep" and verdict == "FAIL":
            verdict, reasons = "PASS", [f"OVERRIDE keep (was: {'; '.join(reasons)})"]
        elif override == "drop":
            verdict, reasons = "FAIL", ["OVERRIDE drop"]

        # passes, but a full position is a big share of a day's trading
        thin = (verdict == "PASS" and adv is not None
                and max_pos_usd > 0.5 * MAX_ADV_SHARE * adv)

        rec.update({"verdict": verdict, "reason": "; ".join(reasons),
                    "years": round(years, 1), "last": round(last, 4),
                    "adv_usd": None if adv is None else round(adv, 0),
                    "adv_basis": adv_basis, "thin": thin})
        rows.append(rec)

    res = pd.DataFrame(rows)
    passed = res if args.keep_failed else res[res["verdict"] == "PASS"]
    keep = cand[cand["ticker"].isin(set(passed["ticker"]))].copy()

    # ---- write instruments.csv (signal universe) ----
    inst = keep[["name", "asset_class", "ticker", "source_type", "exec_ticker", "notes"]]
    inst.to_csv(paths.INSTRUMENTS, index=False)

    # ---- write contract_specs.csv (execution) ----
    spec = keep.copy()
    spec["exec_type"] = spec["source_type"].map(
        {"futures": "futures", "etf": "etf", "fx_spot": "fx"})
    spec = spec[["ticker", "exec_type", "exec_ticker", "multiplier", "price_factor",
                 "unit", "micro_symbol", "micro_multiplier", "notes"]]
    spec.to_csv(paths.CONTRACT_SPECS, index=False)

    # ---- report ----
    paths.ensure(paths.UNIVERSE_OUT)
    rep = os.path.join(paths.UNIVERSE_OUT, "universe_screen.xlsx")
    write_workbook(res, rep, asof=str(today.date()), nav=args.nav, max_pos_usd=max_pos_usd,
                   n_names=n_expected, min_adv=min_adv)

    print(f"\n{(res['verdict']=='PASS').sum()} passed, {(res['verdict']=='FAIL').sum()} rejected")
    for _, r in res[res["verdict"] == "FAIL"].iterrows():
        print(f"  ✗ {r['name']:24s} {r['ticker']:12s} {r['reason']}")
    print(f"\nwrote instruments.csv ({len(inst)} names), contract_specs.csv, {rep}")
    print("next:  python engine/update.py")


if __name__ == "__main__":
    main()
