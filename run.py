"""Politician-trades pipeline: crawl filings, normalise, price, backtest.

    python run.py probe                     # can we reach every source?
    python run.py map                       # lawmaker, committee and leadership tables
    python run.py crawl-house --years 2013-2026
    python run.py ocr-house --years 2026    # OCR scanned paper filings (rows flagged needs_review)
    python run.py crawl-senate --since 01/01/2012
    python run.py build                     # trades table, late flags, official profiles
    python run.py prices                    # Yahoo prices and sectors for traded tickers
    python run.py backtest                  # copy-the-lawmakers test, results workbook
    python run.py all --years 2013-2026

Everything is cached under ./data, so each stage can be re-run without re-downloading.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import datetime as dt
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent
DATA = Path(os.environ.get("PTR_DATA", HERE / "data"))
REPO = DATA / "congress-legislators"
MAP = DATA / "map"
sys.path.insert(0, str(HERE))

from ptrlib.common import Fetcher  # noqa: E402
from ptrlib import house, senate, normalize as N  # noqa: E402

HOSTS = {
    "House Clerk": "https://disclosures-clerk.house.gov/public_disc/financial-pdfs/2026FD.zip",
    "Senate eFD": "https://efdsearch.senate.gov/search/home/",
    "Yahoo prices": "https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=5d&interval=1d",
    "Yahoo cookie": "https://fc.yahoo.com/",
    "SEC tickers": "https://www.sec.gov/files/company_tickers.json",
    "GitHub (lawmaker data)": "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/README.md",
    "Congress.gov API": "https://api.congress.gov/",
    "Federal Register": "https://www.federalregister.gov/api/v1/documents.json?per_page=1",
}


def cmd_probe(a):
    import requests
    ok = True
    for name, url in HOSTS.items():
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "Oaklane research"})
            status = r.status_code
        except Exception as e:
            status = f"blocked or unreachable ({type(e).__name__})"
        good = isinstance(status, int) and status < 500 and status != 403
        ok &= good or name in ("Congress.gov API", "Federal Register", "SEC tickers", "Yahoo cookie")
        print(f"{'OK  ' if good else 'FAIL'} {name:26s} {status}")
    return 0 if ok else 1


def cmd_map(a):
    if not REPO.exists():
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "https://github.com/unitedstates/congress-legislators.git", str(REPO)], check=True)
    else:
        subprocess.run(["git", "-C", str(REPO), "pull", "-q"], check=True)
    MAP.mkdir(parents=True, exist_ok=True)
    for script in ("build_map.py", "build_congress_seats.py"):
        subprocess.run([sys.executable, "-I", str(HERE / "tools" / script), str(REPO), str(MAP)], check=True)
    subprocess.run([sys.executable, "-I", str(HERE / "tools" / "sector_map.py"), str(MAP), str(REPO)], check=True)
    subprocess.run([sys.executable, "-I", str(HERE / "tools" / "build_workbook.py"), str(REPO), str(MAP),
                    str(DATA / "US_Lawmaker_Committee_Map.xlsx")], check=True)


def _years(s):
    if "-" in s:
        a, b = s.split("-")
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in s.split(",")]


def cmd_crawl_house(a):
    f = Fetcher(DATA / "cache", min_gap=a.gap)
    out = DATA / "raw" / "house"; out.mkdir(parents=True, exist_ok=True)
    for y in _years(a.years):
        idx = house.ptr_rows(house.fetch_index(f, y))
        print(f"{y}: {len(idx)} PTRs in the index")
        done = out / f"{y}.jsonl"
        seen = set()
        if done.exists():
            seen = {json.loads(l)["index"]["doc_id"] for l in done.read_text().splitlines() if l.strip()}
        with open(done, "a") as fh:
            for i, row in enumerate(idx):
                if row["doc_id"] in seen:
                    continue
                try:
                    pdf = house.fetch_pdf(f, y, row["doc_id"])
                    recs, meta = house.parse_pdf(pdf, row["doc_id"])
                except Exception as e:
                    recs, meta = [], {"error": str(e)}
                fh.write(json.dumps({"index": row, "meta": meta, "records": recs}, default=str) + "\n")
                if i % 100 == 0:
                    print(f"  {y} {i}/{len(idx)}")


def cmd_ocr_house(a):
    """Read scanned (paper) House PTRs with OCR. Rewrites their lines in data/raw/house/<year>.jsonl;
    every OCR row is flagged needs_review. Re-running skips filings already OCR'd unless --redo."""
    from ptrlib import ocr
    for y in _years(a.years):
        p = DATA / "raw" / "house" / f"{y}.jsonl"
        if not p.exists():
            continue
        lines = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
        todo = [j for j in lines if j["meta"].get("scanned") and (a.redo or j["meta"].get("parser") != "ocr")]
        print(f"{y}: {len(todo)} scanned filings to OCR")
        for i, j in enumerate(todo, 1):
            pdf = (DATA / "cache").glob(f"house/**/{j['index']['doc_id']}.pdf")
            pdf = next(pdf, None)
            try:
                j["records"] = ocr.parse_scanned(pdf.read_bytes(), j["index"]["doc_id"]) if pdf else []
                j["meta"]["parser"] = "ocr"
                j["meta"].pop("error", None)
            except Exception as e:
                j["meta"]["error"] = f"ocr: {e}"
            print(f"  {i}/{len(todo)} {j['index']['doc_id']}: {len(j['records'])} rows")
            p.write_text("".join(json.dumps(x, default=str) + "\n" for x in lines))  # checkpoint


def cmd_crawl_senate(a):
    f = Fetcher(DATA / "cache", min_gap=a.gap)
    ss = senate.SenateSession(f)
    out = DATA / "raw" / "senate"; out.mkdir(parents=True, exist_ok=True)
    listing = list(ss.search_ptrs(start_date=f"{a.since} 00:00:00"))
    print(f"Senate: {len(listing)} PTRs listed ({sum(l['paper'] for l in listing)} paper)")
    done = out / "senate.jsonl"
    seen = set()
    if done.exists():
        seen = {json.loads(l)["listing"]["report_id"] for l in done.read_text().splitlines() if l.strip()}
    with open(done, "a") as fh:
        for i, row in enumerate(listing):
            if row["report_id"] in seen:
                continue
            recs, err = [], None
            if not row["paper"]:
                try:
                    recs = senate.parse_ptr_html(ss.fetch_report(row["report_path"]), row["report_id"])
                except Exception as e:
                    err = str(e)
            fh.write(json.dumps({"listing": row, "records": recs, "error": err}, default=str) + "\n")
            if i % 100 == 0:
                print(f"  senate {i}/{len(listing)}")


def _load_raw():
    from ptrlib.common import parse_date
    mi = N.MemberIndex(REPO)
    rows, report = [], []
    for p in sorted((DATA / "raw" / "house").glob("*.jsonl")):
        for line in p.read_text().splitlines():
            j = json.loads(line)
            idx = j["index"]; idx["filing_date"] = parse_date(idx["filing_date"])
            recs = j["records"]
            report.append({"chamber": "House", "filing_id": idx["doc_id"], "year": idx["year"], "filer": f'{idx["first"]} {idx["last"]}',
                           "trades": len(recs), "scanned": j["meta"].get("scanned"), "parser": j["meta"].get("parser"),
                           "no_amount": sum(1 for r in recs if r.get("amount_low") is None),
                           "no_ticker": sum(1 for r in recs if not r.get("ticker")), "error": j["meta"].get("error")})
            rows += N.house_records(idx, j["meta"], recs, mi)
    sp = DATA / "raw" / "senate" / "senate.jsonl"
    if sp.exists():
        for line in sp.read_text().splitlines():
            j = json.loads(line)
            lst = j["listing"]; lst["date_received"] = parse_date(lst["date_received"])
            report.append({"chamber": "Senate", "filing_id": lst["report_id"], "year": str(lst["date_received"])[:4],
                           "filer": f'{lst["first"]} {lst["last"]}', "trades": len(j["records"]), "scanned": lst["paper"],
                           "parser": "html", "no_amount": sum(1 for r in j["records"] if r.get("amount_low") is None),
                           "no_ticker": sum(1 for r in j["records"] if not r.get("ticker")), "error": j.get("error")})
            rows += N.senate_records(lst, j["records"], mi)
    return N.finalize(rows), pd.DataFrame(report)


def profiles(t: pd.DataFrame) -> pd.DataFrame:
    t = t.copy()
    t["vol_top"] = t["amount_high"].fillna(t["amount_low"])
    t["late"] = t["late"].astype(float)
    t["severely_late"] = t["severely_late"].astype(float)
    g = t.groupby(["bioguide", "filer_name", "chamber", "party"], dropna=False)
    prof = g.agg(trades=("trade_key", "count"), distinct_tickers=("ticker", "nunique"),
                 disclosed_volume_top_of_range=("vol_top", "sum"), on_time_rate=("late", lambda s: 1 - s.mean()),
                 severely_late=("severely_late", "sum"), first_trade=("tx_date", "min"), last_trade=("tx_date", "max")).reset_index()
    top = t.dropna(subset=["ticker"]).groupby("bioguide")["ticker"].agg(lambda s: ", ".join(s.value_counts().head(5).index))
    prof["most_traded"] = prof["bioguide"].map(top)
    return prof.sort_values("trades", ascending=False)


def cmd_build(a):
    trades, report = _load_raw()
    out = DATA / "out"; out.mkdir(parents=True, exist_ok=True)
    trades.to_parquet(out / "trades.parquet")
    q = trades.assign(quarter=pd.to_datetime(trades["tx_date"]).dt.to_period("Q").astype(str))
    quarterly = q.pivot_table(index=["bioguide", "filer_name"], columns=["quarter", "tx_type"], values="trade_key",
                              aggfunc="count", fill_value=0)
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    def _xl(df):  # strip control chars from PDF text that Excel rejects
        return df.apply(lambda c: c.map(lambda v: ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v)
                        if (c.dtype == object or pd.api.types.is_string_dtype(c)) else c)

    with pd.ExcelWriter(out / "politician_trades.xlsx") as xw:
        _xl(trades).to_excel(xw, sheet_name="Trades", index=False)
        _xl(profiles(trades)).to_excel(xw, sheet_name="Official_Profiles", index=False)
        _xl(report).to_excel(xw, sheet_name="Parse_Report", index=False)
        quarterly.to_excel(xw, sheet_name="Quarterly_Activity")
    print(f"{len(trades):,} trades from {report.shape[0]:,} filings; "
          f"{int(report['scanned'].fillna(False).sum()):,} scanned filings need OCR; late share {trades['late'].mean():.1%}")


def cmd_prices(a):
    from ptrlib import prices
    t = pd.read_parquet(DATA / "out" / "trades.parquet")
    tick = t.loc[t["is_stock"].fillna(False) & t["ticker"].notna(), "ticker"].unique().tolist() + [a.bench]
    px, missing = prices.load_prices(tick, a.start, None, DATA / "prices")
    print(f"priced {px.shape[1]:,} tickers; {len(missing):,} unpriced (see data/prices/unpriced_tickers.json)")
    sec = prices.load_sectors(tick, DATA / "prices")
    sec.to_csv(DATA / "prices" / "sectors.csv", index=False)


def cmd_backtest(a):
    from ptrlib import backtest as B
    t = pd.read_parquet(DATA / "out" / "trades.parquet")
    for c in ("tx_date", "disclosure_date", "notification_date"):
        t[c] = pd.to_datetime(t[c]).dt.date
    px = pd.read_parquet(DATA / "prices" / "adj_close.parquet"); px.index = pd.to_datetime(px.index)
    bench = px[a.bench]
    t = t[t["is_stock"].fillna(False) & t["ticker"].notna() & t["bioguide"].notna()]
    seats = pd.read_csv(MAP / "seats_by_congress.csv")
    smap = pd.read_csv(MAP / "sector_map.csv")
    lead = pd.read_csv(MAP / "leadership_history.csv")
    secs = pd.read_csv(DATA / "prices" / "sectors.csv")
    t = N.add_tags(t, seats, smap, lead, secs)
    res, ct_rows, curves = [], [], {}
    for side, types in (("Purchases", ["P"]), ("Sales", ["S", "S (partial)"])):
        ev = B.event_returns(t[t["tx_type"].isin(types)], px, bench)
        res.append(B.summarize(ev, side))
        for gname, mask in B.group_masks(ev).items():
            for w in (None, "amount_mid"):
                ct = B.calendar_time(ev[mask], px, bench, hold=a.hold, weight=w)
                ct_rows.append({"side": side, "group": gname, "weighting": w or "equal", "hold_days": a.hold,
                                **{k: v for k, v in ct.items() if k not in ("series", "bench_series")}})
                if side == "Purchases" and w is None and gname in ("All", "Party leaders", "Committee-relevant") and "series" in ct:
                    curves[gname] = ct["series"]
        ev.to_parquet(DATA / "out" / f"events_{side.lower()}.parquet")
    summary = pd.concat(res)
    out = DATA / "out" / "backtest_results.xlsx"
    with pd.ExcelWriter(out) as xw:
        summary.to_excel(xw, sheet_name="Event_Study", index=False)
        pd.DataFrame(ct_rows).to_excel(xw, sheet_name="Calendar_Time", index=False)
        if curves:
            pd.DataFrame(curves).join(bench.rename("benchmark") / bench.iloc[0], how="left").to_excel(xw, sheet_name="Equity_Curves")
    passed = summary[summary["passes_bar"]]
    print(f"wrote {out}; {len(passed)} group-horizon cells pass the bar")
    if len(passed):
        print(passed[["side", "group", "horizon_days", "events", "mean_abn_after_cost", "t_clustered"]].to_string(index=False))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["probe", "map", "crawl-house", "ocr-house", "crawl-senate", "build", "prices", "backtest", "all"])
    ap.add_argument("--years", default=f"2013-{dt.date.today().year}")
    ap.add_argument("--since", default="01/01/2012")
    ap.add_argument("--gap", type=float, default=1.0, help="seconds between requests")
    ap.add_argument("--start", default="2012-01-01")
    ap.add_argument("--bench", default="SPY")
    ap.add_argument("--hold", type=int, default=126)
    ap.add_argument("--redo", action="store_true", help="ocr-house: redo filings already OCR'd")
    a = ap.parse_args(argv)
    stages = {"probe": cmd_probe, "map": cmd_map, "crawl-house": cmd_crawl_house, "ocr-house": cmd_ocr_house, "crawl-senate": cmd_crawl_senate,
              "build": cmd_build, "prices": cmd_prices, "backtest": cmd_backtest}
    if a.stage == "all":
        if cmd_probe(a):
            print("Some sources are blocked; fix access first.")
            return 1
        for s in ("map", "crawl-house", "ocr-house", "crawl-senate", "build", "prices", "backtest"):
            print(f"== {s}")
            stages[s](a)
        return 0
    return stages[a.stage](a) or 0


if __name__ == "__main__":
    sys.exit(main())
