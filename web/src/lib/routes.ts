/// <reference types="vite/client" />
// Path routing, pure: paths in and out, no browser globals, so the same code names every link on the client and
// in the pre-render. Every page path is relative to the Vite base (import.meta.env.BASE_URL, ends with "/") and
// ends with "/": "" home · "compare/" · "compare/<a>-vs-<b>/" · "calculator/" · "brokers/" (the explorer, its
// state in the query string) · "brokers/<slug>/" · "trading-firms/" · "firms/" · "how-we-measure/". Any other
// address (or an unknown broker or pair) is the not-found page, which GitHub Pages reaches through 404.html.
import { cents, money, placeBrokers, rankWords } from "./broker";
import { asData, metric, slugify, type Data, type Filters, type Firm, type Raw } from "./data";
import { monthLong } from "./format";
import { METRICS, type MetricKey } from "./metrics";
import { SITE_NAME, SITE_URL } from "./site";

/** The Vite base, always ending with "/". */
export const BASE: string = (() => { const b = import.meta.env.BASE_URL || "/"; return b.endsWith("/") ? b : `${b}/`; })();

/** The href of an internal link: the base plus a page path (with any query), used for EVERY internal <a href>. */
export const href = (path: string) => BASE + path.replace(/^\/+/, "");

export type PageName = "home" | "compare" | "calculator" | "brokers" | "trading-firms" | "firms" | "how-we-measure";
export const pagePath = (name: PageName) => (name === "home" ? "" : `${name}/`);
export const brokerPath = (slug: string) => `brokers/${slug}/`;
/** The comparison page of two brokers, in its one canonical order (alphabetical by slug), whichever order is given. */
export const comparePath = (slugA: string, slugB: string) => { const [a, b] = slugA <= slugB ? [slugA, slugB] : [slugB, slugA]; return `compare/${a}-vs-${b}/`; };
/** Two firms in the order their comparison page shows them (the canonical order). */
export const pairOrder = <T extends { slug: string }>(a: T, b: T): [T, T] => (a.slug <= b.slug ? [a, b] : [b, a]);

/** The comparison "compare/" opens with: Robinhood and Fidelity (the first two brokers when either is missing). */
export const DEFAULT_PAIR = ["HOOD", "FIBS"];
export const defaultPair = (d: Data): [Firm, Firm] =>
  pairOrder(d.byId[DEFAULT_PAIR[0]] ?? d.brokers[0], d.byId[DEFAULT_PAIR[1]] ?? d.brokers[1] ?? d.brokers[0]);

export type Route =
  | { page: "home" }
  | { page: "brokers" }
  | { page: "broker"; firm: Firm }
  /** `explicit`: the pair is in the path ("compare/a-vs-b/"); "compare/" shows the default pair and is its own page */
  | { page: "compare"; a: Firm; b: Firm; explicit: boolean }
  | { page: "calculator" }
  | { page: "trading-firms" }
  | { page: "firms" }
  | { page: "how-we-measure" }
  /** any address the site has no page for: an unknown path, broker or pair (pages/NotFound.tsx) */
  | { page: "not-found" };

/** First path segments this app answers to, the old names included (they redirect to the new ones). */
const KNOWN = new Set(["compare", "calculator", "brokers", "trading-firms", "firms", "how-we-measure", "explore", "market-makers", "method", "broker"]);
const segments = (path: string) => path.split("?")[0].split("/").filter(Boolean);
const NOT_FOUND: Route = { page: "not-found" };

/** A firm by slug (in any case), or by its reporter id for links written before slugs existed. */
const firmOf = (d: Data, s: string | undefined): Firm | undefined =>
  (s ? d.bySlug[s] ?? d.bySlug[s.toLowerCase()] ?? d.byId[s] ?? d.byId[s.toUpperCase()] : undefined);

/** The page a path names. An unknown path, broker or pair is the not-found page; "index.html" in place of a page's
 *  last segment names that page (brokers/index.html is the explorer). */
export function parseRoute(data: Data, path: string): Route {
  const d = asData(data);
  const segs = segments(path);
  const sub = segs[1] === "index.html" ? undefined : segs[1];
  switch (segs[0]) {
    case undefined: case "index.html": return { page: "home" };
    case "brokers": case "explore": {
      if (sub == null) return { page: "brokers" };
      const firm = firmOf(d, sub);
      return firm ? { page: "broker", firm } : NOT_FOUND;
    }
    case "broker": { const firm = firmOf(d, sub); return firm ? { page: "broker", firm } : NOT_FOUND; }
    case "compare": {
      if (!sub) { const defs = defaultPair(d); return { page: "compare", a: defs[0], b: defs[1], explicit: false }; }
      const i = sub.indexOf("-vs-");
      const x = i < 0 ? undefined : firmOf(d, sub.slice(0, i)), y = i < 0 ? undefined : firmOf(d, sub.slice(i + 4));
      if (!x || !y) return NOT_FOUND;
      const [a, b] = pairOrder(x, y);
      return { page: "compare", a, b, explicit: true };
    }
    case "calculator": return { page: "calculator" };
    case "trading-firms": case "market-makers": return { page: "trading-firms" };
    case "firms": return { page: "firms" };
    case "how-we-measure": case "method": return { page: "how-we-measure" };
    default: return NOT_FOUND;
  }
}

/** A typed name as a slug ("Robin Hood", "robin%20hood" -> robin-hood), and the same without hyphens for comparing. */
const typed = (s: string) => {
  let t = s;
  try { t = decodeURIComponent(s); } catch { /* a malformed escape: compare it as typed */ }
  return slugify(t);
};
const bare = (s: string) => s.replace(/-/g, "");

/** Optimal string alignment distance: letters added, dropped, changed or swapped with a neighbour ("fidelty" is 1 from
 *  "fidelity", "vangaurd" 1 from "vanguard"). */
function distance(a: string, b: string): number {
  const d = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array<number>(b.length).fill(0)]);
  for (let j = 1; j <= b.length; j++) d[0][j] = j;
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      const c = a[i - 1] === b[j - 1] ? 0 : 1;
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + c);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
    }
  }
  return d[a.length][b.length];
}

/** The firm a mistyped URL name most likely means: its URL name, short name or full name spelled the same but for
 *  hyphens, one starting with the other (at least 3 letters), or a few letters off (1 for 4–5 letters, 2 for 6–9,
 *  3 from 10). The closest wins, the URL name before the other names; a tie between two firms names neither. */
function nearFirm(d: Data, s: string): Firm | null {
  const t = bare(typed(s));
  if (t.length < 3) return null;
  const most = t.length < 4 ? 0 : t.length < 6 ? 1 : t.length < 10 ? 2 : 3;
  let best: Firm | null = null, score = Infinity, tie = false;
  for (const f of d.firms) {
    const keys = [f.slug, slugify(f.short), slugify(f.name)];
    for (let k = 0; k < keys.length; k++) {
      const n = bare(keys[k]);
      if (n.length < 3) continue;
      const off = n === t ? 0 : n.startsWith(t) || t.startsWith(n) ? 1 : distance(t, n) <= most ? 1 + distance(t, n) : Infinity;
      const sc = off + (k ? 0.5 : 0); // the URL name before the short and full names
      if (sc < score - 1e-9) { best = f; score = sc; tie = false; } else if (sc === score && sc < Infinity && best !== f) tie = true;
    }
  }
  return !tie ? best : null;
}

/** For an address the site has no page for: the page it most likely meant, when it is a broker's address (brokers/,
 *  or the old broker/ and explore/) or a pair's (compare/<a>-vs-<b>/) with a mistyped name that is close to exactly one
 *  firm's. Null for any other address, or when no name is close. Pure: the not-found page renders it from the path. */
export function suggestPath(data: Data, path: string): { path: string; name: string } | null {
  const d = asData(data);
  const segs = segments(path);
  const sub = segs[1];
  if (!sub) return null;
  if (segs[0] === "brokers" || segs[0] === "broker" || segs[0] === "explore") {
    const f = firmOf(d, sub) ?? nearFirm(d, sub);
    return f ? { path: brokerPath(f.slug), name: f.short } : null;
  }
  if (segs[0] === "compare") {
    const parts = sub.split(/-(?:vs|v|versus)-/i);
    if (parts.length !== 2) return null;
    const [x, y] = parts.map((p) => firmOf(d, p) ?? nearFirm(d, p));
    if (!x || !y || x === y) return null;
    const [a, b] = pairOrder(x, y);
    return { path: comparePath(a.slug, b.slug), name: `${a.short} vs ${b.short}` };
  }
  return null;
}

/** The canonical path of a route (the not-found page has none: "" here, and no canonical link in its head). */
export function routePath(r: Route): string {
  switch (r.page) {
    case "home": case "not-found": return "";
    case "broker": return brokerPath(r.firm.slug);
    case "compare": return r.explicit ? comparePath(r.a.slug, r.b.slug) : pagePath("compare");
    default: return pagePath(r.page);
  }
}

/** The path this one should be at: null when it names no page (left alone and rendered as the not-found page). */
function canonicalPath(d: Data, path: string): string | null {
  const segs = segments(path);
  if (segs.length && segs[0] !== "index.html" && !KNOWN.has(segs[0])) return null;
  const r = parseRoute(d, path);
  return r.page === "not-found" ? null : routePath(r);
}

/** Where a URL from before this routing should go, or null when it is already right. Pure, so it can be tested
 *  without a browser; `fixLocation` in hooks.ts applies it with history.replaceState.
 *  - a hash route (#/, #/explore?m=…, #/brokers, #/broker/HOOD, #/compare/HOOD/FIBS, #/market-makers, #/method,
 *    #/firms, #/calculator?b=HOOD) becomes the new path and query, reporter ids turned into slugs;
 *  - the old path names (explore/, market-makers/, method/, broker/<id>/), index.html, a missing trailing slash and a
 *    comparison in the other order become their canonical path. */
export function normalizeLocation(data: Data, path: string, search: string, hash: string): { path: string; search: string } | null {
  const d = asData(data);
  if (hash.startsWith("#/")) {
    const [p, q = ""] = hash.slice(2).split("?");
    const segs = p.split("/").filter(Boolean);
    const query = new URLSearchParams(q);
    const slug = (id: string | undefined) => (id && d.byId[id] ? d.byId[id].slug : null);
    let to = "";
    switch (segs[0]) {
      case "explore": case "brokers": {
        to = pagePath("brokers");
        const ex = query.get("ex");
        if (ex) query.set("ex", ex.split(",").filter(Boolean).map((x) => slug(x) ?? x).join(","));
        break;
      }
      // an id the data doesn't know keeps its name in the new path, which then shows the not-found page
      case "broker": to = segs[1] ? brokerPath(slug(segs[1]) ?? segs[1].toLowerCase()) : pagePath("brokers"); break;
      case "compare": {
        const a = slug(segs[1]), b = slug(segs[2]);
        to = a && b ? comparePath(a, b) : segs[1] && segs[2] ? `compare/${(a ?? segs[1]).toLowerCase()}-vs-${(b ?? segs[2]).toLowerCase()}/` : pagePath("compare");
        break;
      }
      case "calculator": { to = pagePath("calculator"); const b = query.get("b"); if (b) query.set("b", slug(b) ?? b); break; }
      case "market-makers": to = pagePath("trading-firms"); break;
      case "method": to = pagePath("how-we-measure"); break;
      case "firms": to = pagePath("firms"); break;
      default: to = "";
    }
    const qs = query.toString();
    return { path: to, search: qs ? `?${qs}` : "" };
  }
  const want = canonicalPath(d, path);
  return want != null && want !== path ? { path: want, search } : null;
}

const HOME_DESCRIPTION = "Which US brokers get you the best price on a trade, from the reports they must publish by law (SEC Rules 605 and 606). Checked for new reports every week.";

/** <title>, meta description and canonical URL per page, so search results and shared links say what the page is about.
 *  The title ends with " · Fills and Fees" except on home. The not-found page has no canonical URL (an empty string) and
 *  asks not to be indexed (`robots`). */
export function describeRoute(data: Data | Raw, path: string, search: string): { title: string; description: string; canonical: string; robots?: string } {
  const d = asData(data);
  const r = parseRoute(d, path);
  if (r.page === "not-found") return { title: `Page not found · ${SITE_NAME}`, description: "There's no page at this address.", canonical: "", robots: "noindex" };
  const canonical = SITE_URL + routePath(r);
  if (r.page === "home") return { title: `${SITE_NAME}: is your broker getting you a good price?`, description: HOME_DESCRIPTION, canonical };
  // descriptions are what a search result shows under the title: each page carries its own numbers where it has them
  const s: Filters = { sp: "Y", ot: "M", b: 199999, month: d.meta.month, quarter: d.meta.quarter, clearing: false };
  const when = monthLong(d.meta.month);
  // above, below or at, decided on the whole cents shown, as the broker page decides it
  const side = (v: number) => (cents(v) < 0 ? "below" : cents(v) > 0 ? "above" : "at");
  const fromMid = (v: number) => `${money(Math.abs(v))} ${side(v)} the midpoint`;
  const cost = (f: Firm) => metric(d, f, s).cost10k;
  let text: string, description: string;
  switch (r.page) {
    case "brokers": {
      // a linked explorer view names its measure; the bare page (and the pre-rendered one) names the page
      const m = new URLSearchParams(search).get("m");
      const M = m && m in METRICS ? METRICS[m as MetricKey] : null;
      text = M ? `${M.label}: ${d.brokers.length} US brokers compared` : "Compare US brokers: the prices they get you, their fees and what they are paid";
      description = `${d.brokers.length} US brokers' trade prices, payments and fees in one sortable table, from the reports they must publish by law.`;
      break;
    }
    case "broker": {
      // a clearing firm's page has prices only: no fees, no yearly cost, no account to open
      text = r.firm.type === "clearing_firm"
        ? `${r.firm.short}, a clearing firm: the prices on the orders it handles`
        : `${r.firm.short} prices and fees: what a $10,000 trade really costs`;
      const c = cost(r.firm);
      // the rank as the page states it (lib/broker.ts), S&P 500 stocks, the page's default
      const places = placeBrokers(d, "Y");
      const p = places.find((x) => x.m.id === r.firm.id);
      description = c == null
        ? `${r.firm.short}: its fees, what it is paid for orders and where its prices rank, from the reports US brokers must publish.`
        : r.firm.type === "clearing_firm"
          ? `${r.firm.short} is a clearing firm: orders it handled cost ${fromMid(c)} per $10,000 of S&P 500 stocks traded in ${when}, from the reports US brokers must publish.`
          : `${r.firm.short}'s customers paid ${fromMid(c)} per $10,000 of S&P 500 stocks traded in ${when}${p ? `, ${rankWords(places, p)} brokers` : ""}. Yearly cost, payments and fees.`;
      break;
    }
    // the bare "compare/" page (the nav link) is a page of its own, not a second copy of the default pair's page
    case "compare": {
      text = r.explicit ? `${r.a.short} vs ${r.b.short}: prices, fees and what you'd pay` : "Compare two US brokers side by side: prices, fees and what you'd pay";
      const ca = cost(r.a), cb = cost(r.b);
      description = !r.explicit
        ? `Pick any two of ${d.brokers.length} US brokers and compare trade prices, fees, payment for order flow and registration side by side.`
        : ca != null && cb != null
          ? `${when}, per $10,000 of S&P 500 stocks traded: ${r.a.short} customers paid ${fromMid(ca)}, ${r.b.short} customers ${money(Math.abs(cb))} ${side(cb)}. Fees and yearly cost compared.`
          : `${r.a.short} vs ${r.b.short}: trade prices, fees, payment for order flow and registration side by side.`;
      break;
    }
    case "calculator":
      text = "Brokerage cost calculator: what your broker costs you per year";
      description = `Enter how you trade and see what each of ${d.brokers.length} US brokers would cost you a year: trade prices, commissions, options fees, idle cash and margin.`;
      break;
    case "trading-firms":
      text = "Which trading firms handle retail orders, and how good their prices are";
      description = "Which trading firms fill each broker's orders (Citadel, Virtu, Jane Street and others) and how good their prices are on the same stocks and order sizes.";
      break;
    case "how-we-measure":
      text = "How we measure brokers";
      description = "Where the numbers come from (SEC Rules 605 and 606), what distance from the midpoint means, and what the data can't show.";
      break;
    case "firms":
      text = "The monthly price reports read here (SEC Rule 605)";
      description = "The monthly SEC Rule 605 price reports this site reads, firm by firm, with how far from the midpoint to the quoted price each firm's customers paid.";
      break;
  }
  return { title: `${text} · ${SITE_NAME}`, description, canonical };
}
