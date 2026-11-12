"""
Compare execution quality on the SAME stocks, so differences in what customers trade drop out.

For every cell = symbol x lot size x order-size bucket (plain market orders, MXXNN, under $200k),
each firm's share of the spread paid (EFQ) is compared with the dollar-weighted average of the
OTHER firms of the same kind in that cell (leave-one-out). A firm's score is its dollar-weighted
average gap, in percentage points of the spread: negative = cheaper than peers on the same stocks.

Usage:
    python parse_605_detail.py      # first
    python pfof_vs_execution.py     # for the payment figures joined below
    python same_stock.py

Outputs:
    reports/same_stock_brokers_<month>.csv         score per broker x stock group, with payment
    reports/same_stock_market_makers_<month>.csv   score per market maker x stock group
"""

import csv
from pathlib import Path

import duckdb

from months import latest_month

DB = Path("data/pfof.duckdb")
FIRMS = Path("firms.csv")
OUT = Path("reports")
MIN_PEERS = 3            # cells need at least this many OTHER firms
EFQ_RANGE = (-5, 5)      # drop cells with absurd ratios (tiny or stale quoted spreads)
RESAMPLES = 2000         # draws for the rank ranges (rank_ranges)

MARKET_MAKERS = {"CDRG": "Citadel Securities", "NITE": "Virtu Americas", "JNST": "Jane Street",
                 "ETMM": "G1 Execution", "HRTF": "HRT Financial", "SOHW": "Two Sigma Securities",
                 "JRET": "Jump Execution", "GTSM": "GTS Securities"}


def _gaps(month, ids):
    """The CTEs behind every same-stock figure: `gaps` = one row per firm x cell with its own EFQ and its peers'."""
    id_list = ", ".join(f"'{i}'" for i in ids)
    return f"""
        WITH cells AS (
            SELECT reporter_id, sp500, symbol, lot, size_bucket,
                   sum(dollars) AS w, sum(dollars * efq) / sum(dollars) AS efq
            FROM detail_605
            WHERE report_month = '{month}' AND order_type = 'MXXNN' AND size_bucket < 200000
              AND reporter_id IN ({id_list}) AND dollars > 0
              AND efq BETWEEN {EFQ_RANGE[0]} AND {EFQ_RANGE[1]}
            GROUP BY ALL
        ),
        tot AS (
            SELECT sp500, symbol, lot, size_bucket, sum(w) AS w_all, sum(w * efq) AS we_all, count(*) AS n
            FROM cells GROUP BY ALL
        ),
        gaps AS (
            SELECT c.reporter_id, c.sp500, c.symbol, c.w, c.efq,
                   (t.we_all - c.w * c.efq) / (t.w_all - c.w) AS peer_efq
            FROM cells c JOIN tot t USING (sp500, symbol, lot, size_bucket)
            WHERE t.n - 1 >= {MIN_PEERS} AND t.w_all > c.w
        )"""


def scores(con, month, ids):
    """Unrounded (the tests in build_site.py rank them); round to one decimal where a figure is shown."""
    return con.execute(_gaps(month, ids) + """
        SELECT reporter_id, sp500,
               100 * sum(w * (efq - peer_efq)) / sum(w) AS gap_pts,
               100 * sum(w * efq) / sum(w)               AS own_efq,
               100 * sum(w * peer_efq) / sum(w)          AS peers_same_stocks,
               count(*)                                  AS cells,
               sum(w) / 1e6                              AS dollars_m
        FROM gaps GROUP BY ALL ORDER BY sp500 DESC, gap_pts""").fetchall()


def rank_ranges(con, month, ids, min_cells=100, draws=RESAMPLES):
    """{(firm, stock group): (lowest, highest)} = the 95% range of a firm's rank on its same-stock gap when the stocks
    are resampled. A place a point or so ahead of the next firm is not a place: on S&P 500 stocks in Sept 2026 the last
    four brokers sat within 1.8 points and each was last in some resamples, while Fidelity was first in all of them.

    A Bayesian bootstrap over stocks: each stock gets a random weight (exponential, mean 1) in each draw, the same weight
    for every firm, and the firms with at least `min_cells` cells are re-ranked. Weights come from a hash of the symbol
    and the draw number, so a rebuild gives the same ranges."""
    rows = con.execute(_gaps(month, ids) + f""",
        keep AS (SELECT reporter_id, sp500 FROM gaps GROUP BY ALL HAVING count(*) >= {min_cells}),
        sym AS (
            SELECT reporter_id, sp500, symbol, sum(w * (efq - peer_efq)) AS a, sum(w) AS w
            FROM gaps SEMI JOIN keep USING (reporter_id, sp500) GROUP BY ALL
        ),
        wts AS (
            SELECT sp500, symbol, r, -ln((hash(symbol, r) % 1000003 + 1) / 1000004.0) AS k
            FROM (SELECT DISTINCT sp500, symbol FROM sym) CROSS JOIN range({draws}) t(r)
        ),
        boot AS (
            SELECT s.reporter_id, s.sp500, x.r, sum(s.a * x.k) / sum(s.w * x.k) AS gap
            FROM sym s JOIN wts x USING (sp500, symbol) GROUP BY ALL
        ),
        ranked AS (SELECT *, rank() OVER (PARTITION BY sp500, r ORDER BY gap) AS rk FROM boot)
        SELECT reporter_id, sp500, quantile_disc(rk, 0.025), quantile_disc(rk, 0.975)
        FROM ranked GROUP BY ALL""").fetchall()
    return {(rid, sp): (int(lo), int(hi)) for rid, sp, lo, hi in rows}


def main():
    con = duckdb.connect(str(DB), read_only=True)
    month = latest_month(con, "detail_605", FIRMS)
    quarter = con.execute("SELECT max(quarter) FROM routing_606").fetchall()[0][0]
    with open(FIRMS, encoding="utf-8") as f:
        brokers = {r["reporter_id"]: r["short_name"] for r in csv.DictReader(f) if r["firm_type"] == "broker"}
    pay_csv = OUT / f"pfof_vs_execution_{month}_{quarter}.csv"
    pay = {}
    if pay_csv.exists():
        with open(pay_csv, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                key = (r["reporter_id"], "Y" if r["stocks"] == "S&P 500" else "N")
                pay[key] = r["payment_pct_of_spread"] or None

    OUT.mkdir(exist_ok=True)
    head = ["firm", "stocks", "gap_pts_vs_peers", "own_efq_pct", "peers_on_same_stocks_pct", "cells", "dollars_m"]
    for label, ids, names in (("brokers", brokers, brokers), ("market_makers", MARKET_MAKERS, MARKET_MAKERS)):
        rows = [(rid, sp, round(gap, 1), round(own, 1), round(peer, 1), cells, round(dm, 1))
                for rid, sp, gap, own, peer, cells, dm in scores(con, month, ids)]
        path = OUT / f"same_stock_{label}_{month}.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(head + (["payment_pct_of_spread"] if label == "brokers" else []))
            for rid, sp, gap, own, peer, cells, dm in rows:
                extra = [pay.get((rid, sp))] if label == "brokers" else []
                w.writerow([names[rid], "S&P 500" if sp == "Y" else "Other stocks", gap, own, peer, cells, dm] + extra)
        print(f"\n{label} ({month}, plain market orders < $200k, same stock x lot x size cells):")
        print(f"  {'firm':22s} {'stocks':6s} {'gap vs peers':>12s} {'own':>6s} {'peers':>6s} {'cells':>7s}")
        for rid, sp, gap, own, peer, cells, dm in rows:
            print(f"  {names[rid]:22s} {'S&P' if sp == 'Y' else 'other':6s} {gap:>+10.1f}pt {own:>5.1f}% {peer:>5.1f}% {cells:>7,}")
        print(f"  -> {path}")


if __name__ == "__main__":
    main()
