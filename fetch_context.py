"""
Download context data used alongside the 605/606 reports. All sources are free and keyless.

Usage:
    pip install requests
    python fetch_context.py                 # everything
    python fetch_context.py --only vix sp500

Saves under data/raw/context/ (raw, never modified):
    sp500_<YYYYMM>.txt                        S&P 500 members on the first day of each report month (flags 605 detail rows)
    sp500_wikipedia.html, sp500_symbols.txt   today's list (the fallback for a month without its own file)
    nasdaqlisted.txt, otherlisted.txt         Nasdaq Trader symbol directory (exchange, ETF flag)
    vix.csv                                   CBOE VIX daily close (FRED series VIXCLS)
    finra_otc_firm_weekly.json                FINRA OTC transparency: weekly non-ATS volume per firm (market-maker share)
    edgar/<ticker>_companyfacts.json          SEC XBRL company facts for listed brokers
    edgar/<ticker>_submissions.json           SEC filing index for the same companies
"""

import argparse
import html
import json
import re
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

OUT = Path("data/raw/context")
DELAY = 1.0

# Listed parents of tracked brokers (SEC CIK). eToro files as a foreign issuer (IFRS facts).
EDGAR_COMPANIES = {
    "HOOD": 1783879,   # Robinhood Markets
    "SCHW": 316709,    # Charles Schwab
    "SOFI": 1818874,   # SoFi Technologies
    "BULL": 1866364,   # Webull Corp
    "ETOR": 1493318,   # eToro Group
    "XYZ": 1512673,    # Block (Cash App Investing)
    "MS": 895421,      # Morgan Stanley (E*TRADE)
}
OTC_START = "2024-04-01"  # matches the 606 history (2024 Q2 onwards)
SP500_FIRST_MONTH = "202608"  # the first month of amended 605 reports (parse_605_detail.FIRST_AMENDED_MONTH)

session = requests.Session()
# FRED stalls on non-browser user agents; SEC's data API accepts this one (see edgar())
session.headers["User-Agent"] = "Mozilla/5.0 (rule605-research; personal academic project)"
SEC_UA = {"User-Agent": "rule605-research personal academic project"}
retry = Retry(total=5, backoff_factor=3, status_forcelist=[429, 500, 502, 503, 504],
              allowed_methods=["GET", "POST"])
session.mount("https://", HTTPAdapter(max_retries=retry))


def save(name, content):
    path = OUT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    tmp.replace(path)
    print(f"  saved {path} ({path.stat().st_size / 1024:,.0f} KB)")


def get(url, **kw):
    time.sleep(DELAY)
    r = session.get(url, timeout=60, **kw)
    r.raise_for_status()
    return r


def sp500_table(page):
    """Tickers in the constituents table of a 'List of S&P 500 companies' page (any revision)."""
    table = page[page.index('id="constituents"'):]
    table = table[:table.index("</table>")]
    syms = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)[1:]:
        cell = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if cell:
            syms.append(html.unescape(re.sub(r"<[^>]+>", "", cell[0])).strip())
    if len(syms) < 490:
        raise RuntimeError(f"only {len(syms)} S&P 500 symbols parsed - page layout changed?")
    return syms


def sp500():
    """The member list of each report month, as it stood on the month's first day.

    A 605 report splits its stocks by the index on the first day of the month it covers: with that list the summary
    report's S&P 500 and other rows are rebuilt from the detailed report exactly (parse_605_detail.py checks it), and
    with any later list they are not. Flagging every month with today's list moved September's same-stock figures by up
    to 0.4 points whenever the index changed (found 12 Nov 2026). The list of a past date never changes, so a month's
    file is written once and kept; today's list is still saved as the fallback for a month that has none.
    """
    failed = []
    y, m = int(SP500_FIRST_MONTH[:4]), int(SP500_FIRST_MONTH[4:])
    now = time.gmtime()
    while (y, m) <= (now.tm_year, now.tm_mon):
        name = f"sp500_{y}{m:02d}.txt"
        if not (OUT / name).exists() and not (Path("sp500") / name).exists():  # sp500/: the months committed to the repo
            try:
                # the last revision at or before 00:00 UTC on the 1st
                info = get("https://en.wikipedia.org/w/api.php", params={
                    "action": "query", "prop": "revisions", "titles": "List of S&P 500 companies", "rvlimit": 1,
                    "rvstart": f"{y}-{m:02d}-01T00:00:00Z", "rvdir": "older", "rvprop": "ids|timestamp",
                    "format": "json"}).json()
                rev = next(iter(info["query"]["pages"].values()))["revisions"][0]
                old = get("https://en.wikipedia.org/w/index.php",
                          params={"title": "List_of_S&P_500_companies", "oldid": rev["revid"]}).text
                save(name, f"# Wikipedia revision {rev['revid']} of {rev['timestamp']}\n" + "\n".join(sp500_table(old)))
            except (requests.RequestException, RuntimeError, ValueError, KeyError, IndexError, StopIteration, TypeError) as e:
                # this month's list waits for the next run (the parser uses the nearest earlier list and says so)
                failed.append(f"{y}-{m:02d} ({type(e).__name__})")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)

    # today's list: only the last fallback, so a change in today's page layout can't stop the month lists above
    page = get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies").text
    save("sp500_wikipedia.html", page)
    save("sp500_symbols.txt", "\n".join(sp500_table(page)))
    if failed:
        raise RuntimeError("no Wikipedia revision for " + ", ".join(failed))


def symbols():
    for name in ("nasdaqlisted.txt", "otherlisted.txt"):
        save(name, get(f"https://www.nasdaqtrader.com/dynamic/SymDir/{name}").content)


def vix():
    save("vix.csv", get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS").content)


def finra_otc():
    """Weekly non-ATS OTC volume per firm, NMS stocks, paged 5,000 rows at a time."""
    url = "https://api.finra.org/data/group/otcMarket/name/weeklySummary"
    rows, offset = [], 0
    while True:
        body = {"limit": 5000, "offset": offset,
                "compareFilters": [{"compareType": "equal", "fieldName": "summaryTypeCode",
                                    "fieldValue": "OTC_W_FIRM"}],
                "dateRangeFilters": [{"fieldName": "weekStartDate", "startDate": OTC_START,
                                      "endDate": time.strftime("%Y-%m-%d")}]}
        time.sleep(DELAY)
        r = session.post(url, json=body, headers={"Accept": "application/json"}, timeout=120)
        r.raise_for_status()
        page = r.json()
        rows += page
        print(f"  FINRA OTC: {len(rows):,} rows")
        if len(page) < 5000:
            break
        offset += 5000
    save("finra_otc_firm_weekly.json", json.dumps(rows))


def edgar():
    for ticker, cik in EDGAR_COMPANIES.items():
        for kind, url in (("companyfacts", f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"),
                          ("submissions", f"https://data.sec.gov/submissions/CIK{cik:010d}.json")):
            try:
                save(f"edgar/{ticker}_{kind}.json", get(url, headers=SEC_UA).content)
            except requests.RequestException as e:
                print(f"  {ticker} {kind}: FAILED ({e})")


SOURCES = {"sp500": sp500, "symbols": symbols, "vix": vix, "finra_otc": finra_otc, "edgar": edgar}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--only", nargs="*", choices=SOURCES, help="fetch only these sources")
    args = p.parse_args()
    for name in args.only or SOURCES:
        print(f"[{name}]")
        try:
            SOURCES[name]()
        except (requests.RequestException, RuntimeError, ValueError) as e:
            print(f"  FAILED: {e} - re-run to retry")


if __name__ == "__main__":
    main()
