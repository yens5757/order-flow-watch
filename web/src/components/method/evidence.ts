// The evidence rows of site.json (build_site.py with stats.py): per stock group, each test's rank correlation (rho), its
// two-sided permutation p-value (100,000 shuffles), 95% bootstrap interval (3,000 resamples) and broker count. Pure, so the
// page's sentences, its summary table and the forest table all read one verdict and can never disagree.
import { andList, payment, SP_GAP } from "../../lib/broker";
import { metric, type Data, type Evidence, type Sp } from "../../lib/data";
import { signed } from "../../lib/format";

/** The tests by what they ask. raw, equal and same are the three payment tests (Home.tsx finds the first two by the same
 *  wording); the rest are what else might explain the prices. */
export type Kind = "raw" | "equal" | "same" | "clientele" | "sizePx" | "sizeTime" | "speed" | "speedSize" | "routing" | "improved";
const KINDS: [Kind, RegExp][] = [
  ["raw", /^Paid more → customers pay more of the spread/],
  ["equal", /^Paid more → customers pay more, at equal share price/],
  ["same", /^Paid more → worse prices on the same stocks/],
  // order size and time to fill, each with the other (or share price) held equal: the specific wordings come first
  ["sizePx", /^Bigger typical order.*equal share price/],
  ["sizeTime", /^Bigger typical order.*equal time to fill/],
  ["clientele", /^Bigger typical order/],
  ["speedSize", /^Slower (fills|execution).*equal order size/],
  ["speed", /^Slower (fills|execution)/],
  ["routing", /^Routing mix/],
  ["improved", /^More (shares|orders) price-improved/],
];
/** A test in a few words, for a list of tests ("order size, time to fill and price improvement"). */
export const KIND_WORDS: Record<Kind, string> = {
  raw: "payment", equal: "payment at equal share price", same: "payment on the same stocks",
  clientele: "order size", sizePx: "order size at equal share price", sizeTime: "order size at equal time to fill",
  speed: "time to fill", speedSize: "time to fill at equal order size", routing: "routing mix", improved: "price improvement",
};
export const kindOf = (claim: string): Kind | null => KINDS.find(([, re]) => re.test(claim))?.[0] ?? null;
export const testOf = (d: Data, kind: Kind, sp: Sp): Evidence | undefined => d.evidence.find((e) => e.sp === sp && kindOf(e.claim) === kind);

/** The claim as shown: "Slower fills" is about speed, and the site says "prices", not "fills", for what customers got. */
export const claimText = (claim: string) => claim.replace(/^Slower fills\b/, "Slower to fill");

/** good: under 0.05 and pointing the way the claim says · bad: under 0.05 the other way · neutral: 0.05 or more. */
export type Verdict = "good" | "bad" | "neutral";
export const verdictOf = (e: Evidence): Verdict => (e.p >= 0.05 ? "neutral" : Math.sign(e.rho) === e.expect ? "good" : "bad");
export const VERDICT: Record<Verdict, string> = { good: "Holds up", bad: "Goes the other way", neutral: "Could be chance" };
export const holds = (e: Evidence | undefined) => !!e && verdictOf(e) === "good";

/** A p-value as printed: under 0.001 as "<0.001" (none of the shuffles came close), three decimals below 0.1 where the
 *  0.05 line falls, two from there. */
export const pText = (p: number) => (p < 0.001 ? "<0.001" : p < 0.1 ? p.toFixed(3) : p.toFixed(2));
export const rhoText = (v: number) => signed(v, 2);
/** Where a value from −1 to +1 sits along the drawn rail, in percent. */
export const railAt = (v: number) => ((Math.max(-1, Math.min(1, v)) + 1) / 2) * 100;

export interface Group { sp: Sp; key: "sp" | "ot"; name: string; label: string }
export const GROUPS: Group[] = [
  { sp: "Y", key: "sp", name: `S&P${SP_GAP}500 stocks`, label: `S&P${SP_GAP}500 stocks` },
  { sp: "N", key: "ot", name: "other stocks", label: "Other stocks" },
];

/** The three payment tests, in the order the page lists them, with the words each one adds. */
export const PAY_TESTS: { kind: Kind; words: string }[] = [
  { kind: "raw", words: "across brokers' averages" },
  { kind: "equal", words: "at equal share price" },
  { kind: "same", words: "on the same stocks and order sizes" },
];

/** The answer to "do brokers paid more give worse prices?", from the three payment tests per stock group (the table
 *  beside it shows each one). A group counts as a yes only when the link holds in all three, so it survives holding share
 *  price equal and comparing the same stocks and order sizes; "Not reliably" otherwise, never "no". */
export function payAnswer(d: Data, without?: string): { lead: string; yes: boolean; held: number; tests: number; where: string[] } {
  // with `without`, each test as it stands with that one broker left out (Evidence.drop)
  const as = (e: Evidence): Evidence => {
    const x = without ? e.drop?.[without] : undefined;
    return x ? { ...e, rho: x[0], p: x[1] } : e;
  };
  const per = GROUPS.map((g) => ({ g, tests: PAY_TESTS.map((t) => testOf(d, t.kind, g.sp)).filter((e) => e != null).map(as) }))
    .filter((x) => x.tests.length);
  const robust = per.filter((x) => x.tests.length === PAY_TESTS.length && x.tests.every((e) => holds(e)));
  const lead = !per.length ? "Not tested yet."
    : robust.length === per.length ? "Yes, in this data."
      : robust.length ? `For ${andList(robust.map((x) => x.g.name))}, yes.`
        : "Not reliably.";
  const all = per.flatMap((x) => x.tests);
  return { lead, yes: robust.length > 0, held: all.filter((e) => holds(e)).length, tests: all.length, where: robust.map((x) => x.g.name) };
}

/** The brokers that decide the payment answer: leaving one of them out, alone, changes how many payment tests hold up.
 *  Each with the answer without it. September 2026: Cash App, which pays its trading firm and has some of the worst prices. */
export interface Decider {
  id: string; name: string;
  /** why it stands out, as a clause between commas (", which pays its trading firm and still has some of the worst prices,"), or "" */
  why: string;
  /** without it: how many of the payment tests hold up, and the stock groups where all three do */
  held: number; tests: number; where: string[];
}
export function deciders(d: Data): Decider[] {
  const ids = new Set(d.evidence.flatMap((e) => Object.keys(e.drop ?? {})));
  const now = payAnswer(d);
  const sps: Sp[] = ["Y", "N"];
  return [...ids].map((id) => ({ id, a: payAnswer(d, id) })).filter((x) => x.a.held !== now.held && d.byId[x.id]).map(({ id, a }) => {
    const f = d.byId[id];
    // "pays its trading firm" as the broker's own page says it (lib/broker.ts payment), and the worst third on price
    const pays = sps.some((sp) => payment(d, metric(d, f, { sp, ot: "M", b: 199999, month: d.meta.month, quarter: d.meta.quarter, clearing: false }), sp).kind === "pays");
    const gaps = d.sameStock.brokers.filter((g) => g.sp === "Y" && g.cells >= 100).sort((x, y) => x.gap - y.gap);
    const at = gaps.findIndex((g) => g.id === id);
    const poor = at >= 0 && at >= gaps.length - Math.ceil(gaps.length / 3);
    const why = [pays ? "pays its trading firm" : "", poor ? `${pays ? "still " : ""}has some of the worst prices` : ""].filter(Boolean);
    return { id, name: f.short, why: why.length ? `, which ${why.join(" and ")},` : "", held: a.held, tests: a.tests, where: a.where };
  });
}

/** Tests that still hold when every test in the table is allowed for (Holm), said by stock group: "order size and time
 *  to fill in both stock groups; price improvement on other stocks". Null when the build has no such flag. */
export function holmSaid(d: Data): { tests: number; held: number; kept: number; said: string; paid: boolean } | null {
  if (!d.evidence.some((e) => e.holm != null)) return null;
  const good = d.evidence.filter((e) => holds(e));
  const kept = good.filter((e) => e.holm);
  const by = (sp: Sp) => kept.filter((e) => e.sp === sp).map((e) => kindOf(e.claim)).filter((k): k is Kind => k != null);
  const y = by("Y"), n = by("N");
  const both = y.filter((k) => n.includes(k));
  const parts = [
    both.length ? `${andList(both.map((k) => KIND_WORDS[k]))} in both stock groups` : "",
    y.some((k) => !both.includes(k)) ? `${andList(y.filter((k) => !both.includes(k)).map((k) => KIND_WORDS[k]))} on ${GROUPS[0].name}` : "",
    n.some((k) => !both.includes(k)) ? `${andList(n.filter((k) => !both.includes(k)).map((k) => KIND_WORDS[k]))} on ${GROUPS[1].name}` : "",
  ].filter(Boolean);
  const isPay = (e: Evidence) => PAY_TESTS.some((t) => t.kind === kindOf(e.claim));
  return { tests: d.evidence.length, held: good.length, kept: kept.length, said: parts.join("; "), paid: good.some(isPay) && !kept.some(isPay) };
}

/** Bigger orders and slower fills go together, so each is tested with the other held equal. True when, in every stock
 *  group tested, at least one of the two no longer holds: the data can't say which of them matters. */
export function sizeOrTime(d: Data): boolean {
  const groups = GROUPS.map((g) => [testOf(d, "sizeTime", g.sp), testOf(d, "speedSize", g.sp)]).filter(([a, b]) => a && b);
  return groups.length > 0 && groups.every(([a, b]) => !holds(a) || !holds(b));
}

/** The groups where a test holds up, by name ("S&P 500 stocks and other stocks" → "both stock groups"). */
export function whereHolds(d: Data, kind: Kind): string | null {
  const ok = GROUPS.filter((g) => holds(testOf(d, kind, g.sp)));
  return !ok.length ? null : ok.length === GROUPS.length ? "both stock groups" : andList(ok.map((g) => g.name));
}

/** The strongest link (|rho|) among a set of tests, over both groups. */
export const strongest = (d: Data, kinds: Kind[]) =>
  Math.max(0, ...d.evidence.filter((e) => { const k = kindOf(e.claim); return k != null && kinds.includes(k); }).map((e) => Math.abs(e.rho)));

/** One row of the forest table: a claim and its result in each group (absent when a group has too few brokers). */
export interface Row { claim: string; sp?: Evidence; ot?: Evidence }
export function rowsOf(d: Data): Row[] {
  const claims: string[] = [];
  for (const e of d.evidence) if (!claims.includes(e.claim)) claims.push(e.claim);
  return claims.map((claim) => ({
    claim,
    sp: d.evidence.find((e) => e.claim === claim && e.sp === "Y"),
    ot: d.evidence.find((e) => e.claim === claim && e.sp === "N"),
  }));
}
