"""
Load amended Rule 605 *detailed* reports (per stock) into DuckDB.

Input : data/raw/605/<firm>/<ID><YYYYMM>.zip  (pipe-delimited .txt inside)
        or      data/raw/605/<firm>/<ID><YYYYMM>.txt  (Citadel publishes the .txt directly)
        sp500/sp500_<YYYYMM>.txt  (S&P 500 members on the month's first day, one ticker per line; committed) or
        data/raw/context/sp500_<YYYYMM>.txt (the same, fetched by fetch_context.py for a month not committed yet;
        sp500_symbols.txt there = today's list, the last fallback)
Output: data/pfof.duckdb, tables `detail_605`, `sp500_symbols` (report_month, symbol) and `sp500_check`

Usage:
    python parse_605_detail.py

One row per firm x month x symbol x lot size (ROUND / ODD / FRACT) x order-size bucket x order type.
Order type is a 5-character code. Decoded (and checked against the data):
    1st  M = market, L = limit
    2nd  Y = marketable (limit orders; X for market orders)
    3rd  Y = beyond-the-midpoint / executable non-marketable limit
    4th  Y = immediate-or-cancel
    5th  Y = submitted with a stop price
So MXXNN = plain market order, LYNNN = marketable limit, MXXNY = market order with a stop.

Weights: a broker routes its orders away, so its executed shares are in CvrdOrderExctdAwayQty;
a market maker fills them itself (CvrdOrderExctdQty). `shares_exec` is the sum of both, and is NOT used by any
analysis: Interactive Brokers writes the same number in both columns, so its sum is double. For market and marketable
limit orders the executed shares are price-improved + at-the-quote + outside-the-quote shares, for every reporter.
Times (e.g. ExctdPIOrdWghtdAvgTime) are in milliseconds.

Zips are extracted once into data/cache/605/ (raw files are never modified).
"""

import re
import zipfile
from pathlib import Path

import duckdb

RAW = Path("data/raw/605")
CACHE = Path("data/cache/605")
CONTEXT = Path("data/raw/context")
LISTS = Path("sp500")  # committed: the member list of each month already published (a public list, pinned for good)
DB = Path("data/pfof.duckdb")
FILE_RE = re.compile(r"^([A-Z0-9]+?)(\d{6})\.(zip|txt)$")
FIRST_AMENDED_MONTH = "202608"
KEEP_MONTHS = 3  # months of detailed reports loaded (see detailed_files)
# a summary figure rebuilt from the detail with the right S&P 500 list agrees to 5 decimals; a wrong list misses by ~0.001
SP500_TOLERANCE = 0.0002

# raw column -> (clean name, type)
COLUMNS = {
    "RprtEntityCd": ("reporter_id", "VARCHAR"),
    "RptDate": ("report_month", "VARCHAR"),
    "Symbol": ("symbol", "VARCHAR"),
    "LotSizeFlag": ("lot", "VARCHAR"),
    "OrderSize": ("size_bucket", "INTEGER"),
    "OrderType": ("order_type", "VARCHAR"),
    "CvrdOrderCnt": ("orders", "DOUBLE"),
    "CvrdOrderSize": ("dollars", "DOUBLE"),
    "CvrdOrderQty": ("shares_covered", "DOUBLE"),
    "CvrdOrderExctdQty": ("shares_exec_here", "DOUBLE"),
    "CvrdOrderExctdAwayQty": ("shares_exec_away", "DOUBLE"),
    "ExctdOrderMidPtAvg": ("midpoint", "DOUBLE"),
    "ExctdOrderAvgQuotSprd": ("quoted_spread", "DOUBLE"),        # $ per share
    "AvgEffctvSprd": ("effective_spread", "DOUBLE"),             # $ per share
    "AvgEffctvSprdPct": ("effective_spread_pct", "DOUBLE"),
    "AvgEFQPct": ("efq", "DOUBLE"),                              # share of quoted spread paid
    "AvgRealSprdPct1sec": ("realized_pct_1s", "DOUBLE"),
    "AvgRealSprdPct15sec": ("realized_pct_15s", "DOUBLE"),
    "AvgRealSprdPct1min": ("realized_pct_1m", "DOUBLE"),
    "ExctdPIOrdersQty": ("pi_shares", "DOUBLE"),
    "ExctdPIOrdWghtdAvgAmtPerShare": ("pi_amount", "DOUBLE"),
    "ExctdPIOrdWghtdAvgTime": ("pi_time_ms", "DOUBLE"),
    "ExctdOrderAtQuotQty": ("at_quote_shares", "DOUBLE"),
    "ExctdOrderOutQuotQty": ("outside_quote_shares", "DOUBLE"),
    "ExctdOutQuotOrdWghtdAvgAmt": ("outside_amount", "DOUBLE"),
    "CvrdOrderQtyto1sec": ("shares_10ms_to_1s", "DOUBLE"),
}


def detailed_files():
    """Yield (path, reporter_id, month) for amended-format detailed reports of the newest KEEP_MONTHS months.

    The site reads one month (months.latest_month needs the one before it to decide which): loading every month since
    August 2026 cost about 2.7 GB of disk per month (raw + extracted text + database), more than a GitHub runner has
    after about half a year."""
    found = []
    for path in sorted(RAW.glob("*/*")):
        m = FILE_RE.match(path.name)
        if m and m.group(2) >= FIRST_AMENDED_MONTH:
            found.append((path, m.group(1), m.group(2)))
    keep = sorted({month for _, _, month in found})[-KEEP_MONTHS:]
    yield from (f for f in found if f[2] in keep)


def cached_txt(path, rid, month):
    """Return a plain .txt path, extracting zips into the cache on first use (and again if the zip is replaced)."""
    if path.suffix == ".txt":
        return path
    out = CACHE / f"{rid}{month}.txt"
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        CACHE.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path) as z:
            name = next((n for n in z.namelist() if n.lower().endswith(".txt")), None)
            if name is None:
                return None
            tmp = out.with_suffix(".part")
            with z.open(name) as src, open(tmp, "wb") as dst:
                while chunk := src.read(1 << 22):
                    dst.write(chunk)
            tmp.replace(out)
    return out


def members(month):
    """(tickers, where they came from) for a report month: its own first-of-month list, else the nearest earlier
    month's, else today's list. A report splits its stocks by the index on the first day of the month it covers."""
    own = {p.name: p for folder in (CONTEXT, LISTS) for p in folder.glob("sp500_??????.txt")}  # the committed copy wins
    for path in [own[n] for n in sorted(own, reverse=True) if n[6:12] <= month] + [CONTEXT / "sp500_symbols.txt"]:
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            return [s.strip() for s in lines if s.strip() and not s.startswith("#")], path.name
    return [], None


def flag_sp500(con):
    """detail_605.sp500 = 'Y' for the members of the month's own list, then check the list against the reports."""
    months = [r[0] for r in con.execute("SELECT DISTINCT report_month FROM detail_605 ORDER BY 1").fetchall()]
    con.execute("CREATE OR REPLACE TABLE sp500_symbols (report_month VARCHAR, symbol VARCHAR)").fetchall()
    used = {}
    for month in months:
        syms, source = members(month)
        used[month] = source
        if source != f"sp500_{month}.txt":
            print(f"WARNING: no S&P 500 list for {month} (run fetch_context.py); using {source or 'none'}")
        if syms:
            con.executemany("INSERT INTO sp500_symbols VALUES (?, ?)", [[month, s] for s in syms])
    # 605 files write class shares as "BRK B" or "BRK/B"; the S&P list uses "BRK.B"
    con.execute("ALTER TABLE detail_605 ADD COLUMN sp500 VARCHAR").fetchall()
    con.execute("""UPDATE detail_605 d SET sp500 = CASE WHEN EXISTS (
                       SELECT 1 FROM sp500_symbols s WHERE s.report_month = d.report_month
                          AND s.symbol = regexp_replace(d.symbol, '[ /]', '.', 'g')) THEN 'Y' ELSE 'N' END""").fetchall()

    # The check: a firm's summary report is its detailed report added up, so with the right member list the summary's
    # own S&P 500 and other figures come back from the detail (market orders under $200,000, weighted by executed
    # shares = price-improved + at the quote + outside the quote). A wrong list misses by about 0.001.
    con.execute("CREATE OR REPLACE TABLE sp500_check (report_month VARCHAR, source VARCHAR, firms INTEGER, "
                "matched INTEGER, worst DOUBLE)").fetchall()
    if not con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'summary_605'").fetchall():
        return
    for month in months:
        got = con.execute("""
            WITH d AS (
                SELECT reporter_id, sp500,
                       sum(sh * effective_spread) / nullif(sum(sh * quoted_spread), 0) AS efq
                FROM (SELECT *, coalesce(pi_shares, 0) + coalesce(at_quote_shares, 0)
                                + coalesce(outside_quote_shares, 0) AS sh FROM detail_605)
                WHERE report_month = ? AND order_type = 'MXXNN' AND size_bucket < 200000 AND sh > 0
                  AND effective_spread IS NOT NULL AND quoted_spread IS NOT NULL
                GROUP BY ALL)
            SELECT d.reporter_id, max(abs(d.efq - s.effective_over_quoted))
            FROM d JOIN summary_605 s ON s.reporter_id = d.reporter_id AND s.sp500 = d.sp500
             AND s.report_month = ? AND s.order_type = 'M' AND s.order_size_bucket = 199999
            WHERE s.effective_over_quoted IS NOT NULL AND d.efq IS NOT NULL
            GROUP BY 1""", [month, month]).fetchall()
        ok = [r for r in got if r[1] < SP500_TOLERANCE]
        worst = max((r[1] for r in ok), default=None)
        con.execute("INSERT INTO sp500_check VALUES (?, ?, ?, ?, ?)", [month, used[month], len(got), len(ok), worst])
        print(f"S&P 500 list {month} ({used[month]}): {len(ok)} of {len(got)} firms' summary reports "
              f"are rebuilt from their detailed reports with it")
        if got and len(ok) < len(got) / 2:
            print(f"WARNING: the S&P 500 list used for {month} does not match what the reports used; "
                  f"same-stock figures for that month are off by a few tenths of a point")


def main():
    files = []
    for path, rid, month in detailed_files():
        try:
            txt = cached_txt(path, rid, month)
        except (zipfile.BadZipFile, OSError, EOFError) as e:  # one damaged file must not stop the weekly run
            print(f"WARNING: skipped {path}: {type(e).__name__}: {e}")
            continue
        if txt is None:
            print(f"SKIP  {path}: no .txt inside")
            continue
        files.append(txt.as_posix())
        print(f"OK    {path.name}")
    if not files:
        print(f"No detailed reports under {RAW}")
        return

    con = duckdb.connect(str(DB))
    select = ", ".join(f'TRY_CAST(NULLIF(TRIM("{raw}"), \'\') AS {typ}) AS {clean}'
                       for raw, (clean, typ) in COLUMNS.items())
    file_list = "[" + ", ".join(f"'{f}'" for f in files) + "]"
    con.execute(f"""
        CREATE OR REPLACE TABLE detail_605 AS
        SELECT {select},
               coalesce(TRY_CAST(NULLIF(TRIM("CvrdOrderExctdQty"), '') AS DOUBLE), 0)
             + coalesce(TRY_CAST(NULLIF(TRIM("CvrdOrderExctdAwayQty"), '') AS DOUBLE), 0) AS shares_exec
        FROM read_csv({file_list}, delim='|', header=true, all_varchar=true, union_by_name=true,
                      null_padding=true, ignore_errors=true)""").fetchall()

    flag_sp500(con)

    rows = con.execute("""SELECT reporter_id, count(*), count(DISTINCT symbol), round(sum(dollars)/1e9, 2)
                          FROM detail_605 GROUP BY 1 ORDER BY 1""").fetchall()
    for rid, n, syms, bn in rows:
        print(f"  {rid:5s} {n:>8,} rows  {syms:>6,} symbols  ${bn:,.2f}B covered orders")
    total = con.execute("SELECT count(*), count(DISTINCT reporter_id) FROM detail_605").fetchall()[0]
    print(f"\ndetail_605: {total[0]:,} rows from {total[1]} reporters -> {DB}")
    con.close()


if __name__ == "__main__":
    main()
