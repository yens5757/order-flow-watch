"""
Export everything the website needs into one JSON file. The React app in web/ renders it.

Usage:
    python build_site.py        # after the parse_* scripts, pfof_vs_execution.py and same_stock.py
    cd web && npm run build     # -> web/dist/ (static site)

Reads : data/pfof.duckdb, firms.csv, fees.csv, reporters_605.csv, data/raw/context/ (symbols, VIX, FINRA OTC)
Writes: web/public/data/site.json

Only derived, aggregated numbers go into the file - no raw report files.
"""

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import duckdb

import same_stock
import stats
from months import latest_month
from parse_606 import canonical_venue

DB = Path("data/pfof.duckdb")
FIRMS = Path("firms.csv")
FEES = Path("fees.csv")  # broker fee facts, checked by hand against each broker's own pages
REPORTERS = Path("reporters_605.csv")
CONTEXT = Path("data/raw/context")
OUT = Path("web/public/data/site.json")

SEG = {"SP500": "Y", "OtherStocks": "N"}
TIME_UNIT = "ms"  # the 605 time fields (avg_execution_time) are milliseconds; the site reads it from meta.timeUnit
# A 606 whose rates and dollars carry the wrong sign, by (CRD, quarter, segment): the filing's own text says the venues
# paid the broker, the quarters either side agree in size and are positive. Shown corrected, and said so wherever the
# figures appear (meta.signFixed). Public (127818), Jan-Mar 2026 stocks: every wholesaler at -17.0 cents per 100 shares
# while the text says "This venue compensated Apex for its order flow" and "Public Investing receives eighty-five
# percent"; 2025Q4 is +16.0 and 2026Q2 +17.0. Its options dollars are negative in 2025Q3, 2025Q4 and 2026Q1 (about
# -$1.2M to -$1.5M) under the same words in every quarter ("compensated Apex ... at a fixed rate of $0.45 per options
# contract ... Public Investing receives eighty percent"); 2025Q2 is +$1.0M and 2026Q2 +$2.0M.
SIGN_REVERSED = {("127818", "2026Q1", "SP500"), ("127818", "2026Q1", "OtherStocks"), ("127818", "2026Q1", "Options"),
                 ("127818", "2025Q3", "Options"), ("127818", "2025Q4", "Options")}
# Venues that charge or rebate access fees (exchanges and ATSs), as web/src/lib/broker.ts EXCHANGE: every other venue a
# 606 lists is a trading firm. Lower-cased venue names; keep the two patterns in step.
EXCHANGE = r"^(nasdaq|nyse|cboe|memx|iex|miax|ltse|box)\b|\bexchange\b|\bats\b|^(coda markets|intelligentcross|blue ocean|bruce markets|level markets)"
# Percent of a broker's market (or marketable limit) orders its 606's listed venues must carry, in every month of the
# quarter, for a rate to count. Across the tracked brokers' 1,150 broker-months nothing lies between 0.11% (ten IBKR
# S&P 500 months, one exchange on almost nothing) and 15.29%, so 10 removes those months and no real rate.
MIN_LISTED = 10
EFQ_RANGE = same_stock.EFQ_RANGE


def read_csv(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def rows(con, sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def rnd(v, n=4):
    # a figure that is not a number (0/0 in a report with no orders) is "no figure": NaN is not valid JSON, and one in
    # site.json would stop every page from loading
    return None if v is None or v != v or v in (float("inf"), float("-inf")) else round(v, n)


def slug(short):
    """URL name of a firm from its short name, e.g. "J.P. Morgan" -> jp-morgan, "E*TRADE" -> etrade, "Cash App" -> cash-app.
    Rule (the site's routes.ts applies the same one as a fallback): lower-case; "&" -> "and"; drop ".", "*" and "'" so
    initials and brand marks stay one word; every other run of characters outside [a-z0-9] -> "-"; trim "-"."""
    s = short.lower().replace("&", "and")
    s = re.sub(r"[.*']", "", s)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def unique_slugs(shorts):
    """Slugs for a list of short names, in order; a repeat gets -2, -3, ... appended."""
    out, seen = [], Counter()
    for short in shorts:
        base = slug(short) or "firm"
        seen[base] += 1
        out.append(base if seen[base] == 1 else f"{base}-{seen[base]}")
    return out


def fee_rows():
    """fees.csv -> one dict per broker, blanks as None (Y/N flags as bools, source_urls as a list).
    A fee cell of "NA" means the product is not offered at all (Stash, Cash App and Wealthfront have no options trading):
    the value is still None, and the key is listed in notOffered so the site can say "not offered" instead of "not checked".
    "VAR" means the rate exists but depends on a balance tier, a program or a separate product (IBKR's tiered cash interest,
    Merrill's quote-only margin): also None, listed in varies, shown as "varies"."""
    yn = {"Y": True, "N": False}
    cols = (("commission", "commission_stock"), ("optionsFee", "options_per_contract"), ("marginRate", "margin_rate_25k"),
            ("cashYield", "cash_yield"), ("transferOut", "transfer_out_full"))

    def num(v):
        return float(v) if v not in (None, "", "NA", "VAR") else None

    return [{"id": r["reporter_id"], "retail": r["retail_self_directed"] == "Y",
             **{k: num(r[c]) for k, c in cols}, "notOffered": [k for k, c in cols if r[c] == "NA"],
             "varies": [k for k, c in cols if r[c] == "VAR"],
             "crd": r["crd"] or None, "sipc": yn.get(r["sipc"]),
             "sources": [u for u in r["source_urls"].split() if u.startswith("http")],
             "checked": r["checked_on"], "confidence": r["confidence"],
             # shown on the page: what plan or entity the row is about; a required plan fee the yearly figure leaves out
             "note": (r.get("public_note") or "").strip() or None, "planNote": (r.get("plan_fee_note") or "").strip() or None}
            for r in read_csv(FEES)]


def etf_symbols():
    out = set()
    for name, sym_col in (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol")):
        path = CONTEXT / name
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        hdr = lines[0].split("|")
        si, ei = hdr.index(sym_col), hdr.index("ETF")
        out |= {p[si] for p in (line.split("|") for line in lines[1:]) if len(p) > ei and p[ei] == "Y"}
    return out


def main():
    con = duckdb.connect(str(DB), read_only=True)
    firms = [f for f in read_csv(FIRMS) if f["firm_type"] in ("broker", "clearing_firm")]
    brokers = {f["reporter_id"]: f for f in firms if f["firm_type"] == "broker"}
    crds = sorted({f["crd_606"] for f in firms if f["crd_606"]})
    crd_list = ", ".join(f"'{c}'" for c in crds)
    directory = {r["reporter_id"]: r for r in read_csv(REPORTERS)}
    fees = fee_rows()
    fee_crd = {f["id"]: f["crd"] for f in fees if f["crd"]}  # fills a CRD firms.csv lacks (brokers with no 606 of their own)
    # the newest month nearly every tracked broker has filed, not max(): firms that post a month early would give a
    # month with no broker in it (months.py); rows from a later month stay out of the site until it counts
    month = latest_month(con, "summary_605", FIRMS)
    quarter = con.execute("SELECT max(quarter) FROM routing_606").fetchall()[0][0]
    detail_month = latest_month(con, "detail_605", FIRMS)

    # ---- Rule 605 summary rows, all firms (drives the filters in the explorer), up to the site's month
    exec_rows = rows(con, f"""
        SELECT reporter_id AS id, report_month AS m, sp500 AS sp, order_type AS ot, order_size_bucket AS b,
               effective_over_quoted AS efq, pct_price_improved AS pi, pct_at_quote_or_better AS aq,
               quoted_spread_pct AS qs, avg_order_dollars AS sz, avg_midpoint_price AS px,
               avg_execution_time AS t, realized_spread_pct_1m AS rs1
        FROM summary_605 WHERE order_type IN ('M', 'ML') AND report_month <= '{month}'""")
    exec_cols = ["id", "m", "sp", "ot", "b", "efq", "pi", "aq", "qs", "sz", "px", "t", "rs1"]
    exec_out = [[r[c] if c in ("id", "m", "sp", "ot", "b") else rnd(r[c], 6) for c in exec_cols] for r in exec_rows]

    reporters = {}
    for r in rows(con, "SELECT reporter_id AS id, any_value(designated_participant) AS dp FROM summary_605 GROUP BY 1"):
        d = directory.get(r["id"], {})
        reporters[r["id"]] = {"name": d.get("name") or r["id"],
                              "cat": d.get("category") or ("Exchange" if r["dp"] != "T" else "Unclassified")}

    # ---- Rule 606: payment rates, dollar totals, venue mix
    # One report per tracked CRD and quarter: the file with the latest date in its name, then the highest version.
    # parse_606.py keeps two files apart when their context labels differ (labels drift, and Webull's carries an upload
    # timestamp), so a corrected filing would be averaged with the one it replaces and every share would double. None of
    # the tracked brokers files two genuine reports a quarter; a dropped file is printed so it is seen.
    con.execute(f"""
        CREATE OR REPLACE TEMP VIEW r606 AS
        SELECT r.* FROM routing_606 r JOIN (
            SELECT crd, quarter, arg_max(source_file,
                       regexp_extract(source_file, '_(\\d{{8}})\\.xml$', 1)
                       || lpad(coalesce(nullif(regexp_extract(source_file, '_V(\\d+)_', 1), ''), '0'), 3, '0')) AS keep
            FROM routing_606 WHERE crd IN ({crd_list}) GROUP BY ALL) k
          ON r.crd = k.crd AND r.quarter = k.quarter AND r.source_file = k.keep""").fetchall()
    for dup in rows(con, f"""SELECT crd, quarter, count(DISTINCT source_file) AS n FROM routing_606
                             WHERE crd IN ({crd_list}) GROUP BY ALL HAVING count(DISTINCT source_file) > 1"""):
        print(f"WARNING: CRD {dup['crd']} has {dup['n']} 606 files for {dup['quarter']}: only the latest is used")
    # A month's rate counts only when the venues the report lists carry at least MIN_LISTED percent of the broker's orders
    # of that type; otherwise the quarter's rate is null and the site says "Not shown" (lib/broker.ts payment():
    # "missing"), with no fallback to an older quarter, because the broker did file. Interactive Brokers' report lists
    # venues for about 0.1% of its S&P 500 market orders (every month since Nov 2025 bar Apr 2026): the "rate" from that
    # was one exchange fee on almost nothing, shown as "not paid", while the same report's text says each market maker pays
    # IBKR 12% of the spread on IBKR Lite orders. moomoo's listed venues carry 41-58% and stay in.
    pay = rows(con, f"""
        WITH m AS (
            SELECT crd, quarter, month, segment,
                   CASE WHEN sum(market_pct) >= {MIN_LISTED}
                        THEN sum(market_pct * coalesce(pmt_market_cph, 0)) / sum(market_pct) END AS m_cph,
                   CASE WHEN sum(marketable_limit_pct) >= {MIN_LISTED}
                        THEN sum(marketable_limit_pct * coalesce(pmt_marketable_limit_cph, 0)) / sum(marketable_limit_pct) END AS ml_cph,
                   sum(coalesce(market_pct, 0)) AS m_listed, sum(coalesce(marketable_limit_pct, 0)) AS ml_listed
            FROM r606 WHERE crd IN ({crd_list}) AND segment IN ('SP500', 'OtherStocks') GROUP BY ALL)
        SELECT crd, quarter, segment,
               -- a quarter's rate only when every month of it qualifies: IBKR's Apr-Jun 2026 S&P 500 rate would otherwise
               -- be April alone (95 cents per 100 shares, the one month its report named a firm for those orders)
               CASE WHEN count(m_cph) = count(*) THEN avg(m_cph) END AS m_cph,
               CASE WHEN count(ml_cph) = count(*) THEN avg(ml_cph) END AS ml_cph,
               avg(m_listed) AS m_listed, avg(ml_listed) AS ml_listed FROM m GROUP BY ALL""")
    flip = lambda v: None if v is None else -v
    fixed = set()  # what was flipped: a report re-filed with the right sign is left as filed
    for p in pay:
        key, ref = (p["crd"], p["quarter"], p["segment"]), p["m_cph"] if p["m_cph"] is not None else p["ml_cph"]
        if key in SIGN_REVERSED and ref is not None and ref < 0:
            p["m_cph"], p["ml_cph"] = flip(p["m_cph"]), flip(p["ml_cph"])
            fixed.add(key)
    # UNA-02: the payment quarter the site shows is the newest one that at least half of the tracked brokers' reports are
    # in. FINRA's first bulk file for a quarter can hold a handful of them, or none, and max() over every filer would then
    # leave every broker with no figure; a later quarter's rows wait until it counts.
    filers = defaultdict(set)
    for p in pay:
        filers[p["quarter"]].add(p["crd"])
    if filers:
        most = max(len(v) for v in filers.values())
        quarter = max(q for q, v in filers.items() if len(v) * 2 >= most)
    pay = [p for p in pay if p["quarter"] <= quarter]
    # [crd, quarter, stock group, market rate, marketable-limit rate, then the percent of each order type the report's
    # listed venues carry]: a null rate with a share above zero = the report names venues for almost none of those orders
    # (MIN_LISTED); a null rate with a share of zero = the broker had no such orders
    pay_out = [[p["crd"], p["quarter"], SEG[p["segment"]], rnd(p["m_cph"], 2), rnd(p["ml_cph"], 2),
                rnd(min(p["m_listed"], 100), 3), rnd(min(p["ml_listed"], 100), 3)] for p in pay]
    usd = rows(con, f"""
        WITH v AS (
            SELECT crd, quarter, segment, NOT regexp_matches(lower(coalesce(venue, '')), '{EXCHANGE}') AS firm,
                   coalesce(pmt_market_usd, 0) + coalesce(pmt_marketable_limit_usd, 0)
                       + coalesce(pmt_nonmarketable_limit_usd, 0) + coalesce(pmt_other_usd, 0) AS usd
            FROM r606 WHERE crd IN ({crd_list}))
        SELECT crd, quarter, segment, sum(usd) AS usd, sum(CASE WHEN firm THEN usd ELSE 0 END) AS firms
        FROM v GROUP BY ALL""")
    for u in usd:
        key = (u["crd"], u["quarter"], u["segment"])
        if key in SIGN_REVERSED and (u["usd"] or 0) < 0:
            u["usd"], u["firms"] = flip(u["usd"]), flip(u["firms"])
            fixed.add(key)
    # [crd, quarter, segment, net dollars from every venue, the part from trading firms (exchange rebates and fees left out)]
    usd_out = [[u["crd"], u["quarter"], u["segment"], rnd(u["usd"], 0), rnd(u["firms"], 0)] for u in usd if u["quarter"] <= quarter]
    venues = rows(con, f"""
        WITH n AS (SELECT crd, quarter, segment, count(DISTINCT month) AS months
                   FROM r606 WHERE crd IN ({crd_list}) GROUP BY ALL)
        SELECT r.crd, r.quarter, r.segment, r.venue,
               sum(coalesce(r.market_pct, 0)) / nullif(any_value(n.months), 0) AS mkt,
               sum(coalesce(r.marketable_limit_pct, 0)) / nullif(any_value(n.months), 0) AS ml,
               sum(r.market_pct * r.pmt_market_cph) / nullif(sum(r.market_pct), 0) AS m_cph,
               sum(r.marketable_limit_pct * r.pmt_marketable_limit_cph) / nullif(sum(r.marketable_limit_pct), 0) AS ml_cph
        FROM r606 r JOIN n USING (crd, quarter, segment)
        WHERE r.crd IN ({crd_list}) AND r.segment IN ('SP500', 'OtherStocks')
        GROUP BY ALL HAVING sum(coalesce(r.market_pct, 0)) + sum(coalesce(r.marketable_limit_pct, 0)) > 0""")
    for v in venues:
        if (v["crd"], v["quarter"], v["segment"]) in fixed:
            v["m_cph"], v["ml_cph"] = flip(v["m_cph"]), flip(v["ml_cph"])
    venue_out = [[v["crd"], v["quarter"], SEG[v["segment"]], v["venue"], rnd(v["mkt"], 1), rnd(v["ml"], 1),
                  rnd(v["m_cph"], 2), rnd(v["ml_cph"], 2)] for v in venues if v["quarter"] <= quarter]

    # ---- Per broker x stock group, market orders < $200k: payment % of spread, cost, market maker's margin
    base = {(r["id"], r["sp"]): r for r in exec_rows if r["m"] == month and r["ot"] == "M" and r["b"] == 199999}
    # Payment per broker: the latest quarter, or the one before it for a broker that has not filed the latest yet.
    # FINRA's first bulk file for a quarter misses late filers (2026Q3 arrived with 256 of 290 brokers: Cash App and
    # Public were missing), and dropping them would change the sample, not the answer; a later re-download fills them in.
    prev_q = max((p["quarter"] for p in pay if p["quarter"] < quarter), default=None)
    pay_now, pay_q, pay_listed = {}, {}, {}
    for q in (prev_q, quarter):  # the latest quarter overwrites the fallback where both exist
        for p in pay:
            if q and p["quarter"] == q:
                pay_now[(p["crd"], SEG[p["segment"]])] = p["m_cph"]
                pay_q[(p["crd"], SEG[p["segment"]])] = q
                pay_listed[(p["crd"], SEG[p["segment"]])] = p["m_listed"]
    money, raw = [], {}  # raw: the same figures unrounded, for the tests (rounding to 2 decimals ties near-equal brokers)
    for rid, f in brokers.items():
        for sp in "YN":
            e = base.get((rid, sp))
            if not e or e["efq"] is None:
                continue
            cph = pay_now.get((f["crd_606"], sp))
            pay_pct = cph / e["px"] / e["qs"] / 100 if cph is not None and e["px"] and e["qs"] else None
            mm = 100 * e["rs1"] / e["qs"] if e["rs1"] is not None and e["qs"] else None
            raw[(rid, sp)] = {"pay": pay_pct, "cust": 100 * e["efq"], "sz": e["sz"], "t": e["t"], "px": e["px"],
                              "pi": 100 * e["pi"] if e["pi"] is not None else None}
            money.append({"id": rid, "sp": sp, "cust": rnd(100 * e["efq"], 2), "pay": rnd(pay_pct, 2),
                          "payQ": pay_q.get((f["crd_606"], sp)) if cph is not None else None,
                          # percent of its market orders the report's listed venues carry (the rate is their average)
                          "listed": rnd(min(pay_listed[(f["crd_606"], sp)], 100), 0) if cph is not None else None,
                          "mmKeeps": rnd(mm, 2), "sz": rnd(e["sz"], 0), "t": rnd(e["t"], 1),
                          "pi": rnd(100 * e["pi"], 2) if e["pi"] is not None else None})

    # ---- Same-stock scores (detailed 605) and what routing alone would predict
    gaps = {}
    same = {"brokers": [], "marketMakers": []}
    for label, ids_map in (("brokers", {k: f["short_name"] for k, f in brokers.items()}),
                           ("marketMakers", same_stock.MARKET_MAKERS)):
        # rk: the 95% range of the firm's rank when the stocks are resampled ("the best" needs a range of one place)
        ranges = same_stock.rank_ranges(con, detail_month, ids_map)
        for rid, sp, gap, own, peer, cells, dm in same_stock.scores(con, detail_month, ids_map):
            same[label].append({"id": rid, "sp": sp, "gap": rnd(gap, 1), "own": rnd(own, 1), "peers": rnd(peer, 1),
                                "cells": cells, "usd": rnd(dm, 0),  # usd: $ millions traded in the matched cells
                                **({"rk": list(ranges[(rid, sp)])} if (rid, sp) in ranges else {})})
            gaps[(label, rid, sp)] = (gap, cells)  # unrounded
    mm_gap = {(name, sp): gaps[("marketMakers", rid, sp)][0]
              for rid, name in same_stock.MARKET_MAKERS.items() for sp in "YN" if ("marketMakers", rid, sp) in gaps}
    # the routing mix of the latest quarter, or of the quarter before for a broker that has not filed the latest yet (the
    # same rule as its payment; before 12 Nov 2026 a late filer was silently left out of the routing test)
    mixes = defaultdict(dict)
    for v in venues:
        mixes[(v["crd"], SEG[v["segment"]], v["quarter"])][v["venue"]] = v["mkt"] or 0
    shares = {(crd, sp): mix for q in (prev_q, quarter) for (crd, sp, vq), mix in mixes.items() if q and vq == q}
    implied, implied_raw = [], []
    for rid, f in brokers.items():
        for sp in "YN":
            mix = shares.get((f["crd_606"], sp))
            actual = gaps.get(("brokers", rid, sp))
            if not mix or not actual or actual[1] < 100:
                continue
            tot = sum(mix.values())
            cov = sum(s for vn, s in mix.items() if (vn, sp) in mm_gap)
            if tot and cov / 100 > 0.5:
                imp = sum(s * mm_gap[(vn, sp)] for vn, s in mix.items() if (vn, sp) in mm_gap) / cov
                implied.append({"id": rid, "sp": sp, "actual": rnd(actual[0], 1), "coverage": round(min(cov, 100) / 100, 3),
                                "implied": round(imp, 1)})
                implied_raw.append((rid, sp, imp, actual[0]))

    # ---- The evidence table: each claim with its rank correlation, permutation p-value and 95% interval
    evidence, samples = [], []

    def add(claim, sp, items, expect):
        """expect = the sign of rho that would support the claim (+1 or -1).
        items are (broker id, x, y) or (broker id, x, y, control): a fourth value makes it a partial correlation."""
        items = [p for p in items if None not in p]
        cols = [list(c) for c in zip(*items)] if items else [[], [], []]
        res = stats.test(cols[1], cols[2], cols[3] if len(cols) > 3 else None)
        if res:
            evidence.append({"claim": claim, "sp": sp, "expect": expect, **res})
            samples.append(cols)

    for sp in "YN":
        r = {rid: v for (rid, s), v in raw.items() if s == sp}
        gap = {rid: g for (label, rid, s), (g, cells) in gaps.items() if label == "brokers" and s == sp and cells >= 100}
        on_gap = lambda key, control=None: [(k, r[k][key], g) + ((r[k][control],) if control else ())
                                            for k, g in gap.items() if k in r]
        add("Paid more → customers pay more of the spread", sp, [(k, v["pay"], v["cust"]) for k, v in r.items()], 1)
        # brokers paid most have customers in cheap, wide-spread stocks; hold share price equal
        add("Paid more → customers pay more, at equal share price", sp,
            [(k, v["pay"], v["cust"], v["px"]) for k, v in r.items()], 1)
        add("Paid more → worse prices on the same stocks", sp, on_gap("pay"), 1)
        add("Bigger typical order (clientele) → better prices on the same stocks", sp, on_gap("sz"), -1)
        # the same two controls the payment link gets: share price, and how long orders take (bigger orders and slower
        # fills are largely the same brokers, so each is tested with the other held equal)
        add("Bigger typical order → better prices, at equal share price", sp, on_gap("sz", "px"), -1)
        add("Bigger typical order → better prices, at equal time to fill", sp, on_gap("sz", "t"), -1)
        add("Slower fills → better prices on the same stocks", sp, on_gap("t"), -1)
        add("Slower fills → better prices, at equal order size", sp, on_gap("t", "sz"), -1)
        add("Routing mix predicts a broker's same-stock prices", sp,
            [(rid, imp, act) for rid, s, imp, act in implied_raw if s == sp], 1)
        add("More shares price-improved → customers pay less", sp, [(k, v["pi"], v["cust"]) for k, v in r.items()], -1)

    # Many tests: which still count when all of them are allowed for (Holm). And one broker at a time left out, for the
    # payment tests and the two that carry the site's other finding (order size, time to fill): `turn` = the brokers whose
    # removal alone turns that test's verdict (under 0.05 the expected way, or not). A broker that turns a payment test is
    # named in all of them (`drop`: its id -> [rho, p] without it, from 100,000 shuffles so a p near 0.05 does not change
    # side between builds), and the pages say what the answer would be without it. Sept 2026: only Cash App, which pays
    # its trading firm and has some of the worst prices; in August its removal changed no answer.
    holds = lambda e, rho, p: p < 0.05 and (rho > 0) == (e["expect"] > 0)
    for e, keep in zip(evidence, stats.holm([e["p"] for e in evidence])):
        e["holm"] = keep
    paid = lambda e: e["claim"].startswith("Paid more")
    headline = lambda e: paid(e) or e["claim"].endswith("better prices on the same stocks")
    arg = lambda c: (c[1], c[2], c[3] if len(c) > 3 else None)
    left_out = {}
    for i, (e, c) in enumerate(zip(evidence, samples)):
        if headline(e):
            left_out[i] = stats.without_each(*arg(c))
            # an undefined result without a broker (NaN) says nothing either way
            left_out[i] = [(rho, p) if rho == rho and p == p else (e["rho"], e["p"]) for rho, p in left_out[i]]
            e["turn"] = [rid for rid, (rho, p) in zip(c[0], left_out[i]) if holds(e, rho, p) != holds(e, e["rho"], e["p"])]
    deciders = {rid for e in evidence if paid(e) for rid in e["turn"]}
    for i, (e, c) in enumerate(zip(evidence, samples)):
        if paid(e):
            e["drop"] = {}
            for rid in sorted(deciders & set(c[0])):
                k = c[0].index(rid)
                x, y, z = (None if v is None else v[:k] + v[k + 1:] for v in arg(c))
                rho = stats.spearman(x, y) if z is None else stats.partial_spearman(x, y, z)
                p = stats.perm_p(x, y, n=stats.SHUFFLES, z=z)
                if rho == rho and p == p:
                    e["drop"][rid] = [round(rho, 3), round(p, 3)]

    # ---- Detailed 605 breakdowns: lot type, price tier, order mix
    etfs = sorted(etf_symbols())
    con.execute("CREATE TEMP TABLE etf AS SELECT unnest(?::VARCHAR[]) AS symbol", [etfs]).fetchall()
    bid = ", ".join(f"'{b}'" for b in brokers)
    mkt = f"""FROM detail_605 WHERE report_month = '{detail_month}' AND order_type = 'MXXNN' AND size_bucket < 200000
              AND dollars > 0 AND efq BETWEEN {EFQ_RANGE[0]} AND {EFQ_RANGE[1]} AND reporter_id IN ({bid})"""
    lots = rows(con, f"""SELECT reporter_id AS id, sp500 AS sp, lot, sum(dollars * efq) / sum(dollars) * 100 AS efq,
                         sum(orders) AS orders, sum(dollars) AS dollars {mkt} GROUP BY ALL""")
    tiers = rows(con, f"""SELECT reporter_id AS id,
                 CASE WHEN symbol IN (SELECT symbol FROM etf) THEN 'ETF' ELSE 'Stock' END AS kind,
                 CASE WHEN midpoint < 5 THEN 0 WHEN midpoint < 20 THEN 1 WHEN midpoint < 100 THEN 2 ELSE 3 END AS tier,
                 sum(dollars * efq) / sum(dollars) * 100 AS efq, sum(dollars) AS dollars
                 {mkt} AND sp500 = 'N' GROUP BY ALL""")
    mix = rows(con, f"""SELECT reporter_id AS id, sum(orders) AS orders,
                 sum(orders) FILTER (WHERE order_type LIKE 'M%') / sum(orders) * 100 AS market,
                 sum(orders) FILTER (WHERE lot = 'FRACT') / sum(orders) * 100 AS fractional
                 FROM detail_605 WHERE report_month = '{detail_month}' AND reporter_id IN ({bid}) GROUP BY 1""")

    # ---- Context: market makers' share of off-exchange volume (FINRA), VIX
    otc = []
    otc_path = CONTEXT / "finra_otc_firm_weekly.json"
    if otc_path.exists():
        vol, tot = defaultdict(Counter), Counter()
        otc_rows = json.loads(otc_path.read_text(encoding="utf-8"))
        # FINRA publishes T1 two weeks after a week and T2 four weeks after: a week counts once both are there
        full_weeks = {r["weekStartDate"] for r in otc_rows if r.get("tierIdentifier") == "T2"}
        for r in otc_rows:
            # exchange-listed stocks only (FINRA tiers T1 and T2): the OTCE tier is unlisted stocks, where share counts are
            # huge and one firm (GTS) dominates, which made it look like the third-largest firm in listed stocks
            if r.get("tierIdentifier") not in ("T1", "T2") or r["weekStartDate"] not in full_weeks:
                continue
            q = f"{r['weekStartDate'][:4]}Q{(int(r['weekStartDate'][5:7]) - 1) // 3 + 1}"
            v = r.get("totalWeeklyShareQuantity") or 0
            # same name cleaning as 606 venues: "HRT FINANCIAL LP" -> "HRT Financial"
            vol[q][canonical_venue(r.get("marketParticipantName") or "?", None)[0]] += v
            tot[q] += v
        recent = Counter()
        for q in sorted(tot)[-4:]:
            recent.update(vol[q])
        top = [n for n, _ in recent.most_common(6)]
        otc = [{"q": q, "firm": n, "share": round(100 * vol[q][n] / tot[q], 2)} for q in sorted(tot) for n in top]
    vix = defaultdict(list)
    vix_path = CONTEXT / "vix.csv"
    if vix_path.exists():
        for r in read_csv(vix_path):
            k = list(r)
            try:
                vix[r[k[0]][:7]].append(float(r[k[1]]))
            except ValueError:
                pass

    data = {
        "meta": {"built": date.today().isoformat(), "month": month, "detailMonth": detail_month, "timeUnit": TIME_UNIT,
                 "feesChecked": max((f["checked"] for f in fees if f["checked"]), default=None),
                 "feesFrom": min((f["checked"] for f in fees if f["checked"]), default=None),
                 "months": sorted({r["m"] for r in exec_rows}), "quarter": quarter,
                 "quarters": sorted({p["quarter"] for p in pay}),
                 "payFallback": sorted({m["id"] for m in money if m["payQ"] and m["payQ"] != quarter}),
                 # filings shown with their signs corrected (SIGN_REVERSED), as [reporter id, quarter, segment]
                 "signFixed": sorted([f["reporter_id"], q, seg] for f in firms for c, q, seg in fixed if f["crd_606"] == c),
                 "vix": {m: round(sum(v) / len(v), 1) for m, v in sorted(vix.items()) if m >= "2024-04"}},
        "firms": [{"id": f["reporter_id"], "name": f["name"], "short": f["short_name"], "slug": s, "type": f["firm_type"],
                   "crd": f["crd_606"] or fee_crd.get(f["reporter_id"]),
                   # one public sentence on who the payment in its 606 goes to, when that is not simply the broker
                   **({"payNote": f["payment_note"].strip()} if (f.get("payment_note") or "").strip() else {})}
                  for f, s in zip(firms, unique_slugs(f["short_name"] for f in firms))],
        "fees": fees,
        "marketMakers": [{"id": k, "name": v} for k, v in same_stock.MARKET_MAKERS.items()],
        "reporters": reporters,
        "execCols": exec_cols, "exec": exec_out,
        "pay": pay_out, "usd": usd_out, "venues": venue_out,
        "money": money, "sameStock": same, "implied": implied, "evidence": evidence,
        "lots": [{k: rnd(v, 2) if isinstance(v, float) else v for k, v in r.items()} for r in lots],
        "tiers": [{k: rnd(v, 2) if isinstance(v, float) else v for k, v in r.items()} for r in tiers],
        "orderMix": [{k: rnd(v, 1) if isinstance(v, float) else v for k, v in r.items()} for r in mix],
        "otc": otc,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False), encoding="utf-8")  # NaN anywhere fails the build here, not the site
    print(f"{len(exec_out)} 605 rows, {len(evidence)} tests, {len(implied)} routing checks, {len(fees)} fee rows -> {OUT} "
          f"({OUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
