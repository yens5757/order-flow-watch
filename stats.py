"""
Small-sample statistics without numpy/scipy: Spearman rank correlation, permutation p-values and
bootstrap confidence intervals. With ~14 brokers, these are the honest tools (no normality assumed).
"""

import random
import statistics as st

# shuffles behind every published p-value: at 10,000 a p near 0.05 could land either side from one build to the next
SHUFFLES = 100_000


def ranks(v):
    """1-based ranks; tied values share their average rank."""
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    k = 0
    while k < len(v):
        j = k
        while j + 1 < len(v) and v[order[j + 1]] == v[order[k]]:
            j += 1
        for m in range(k, j + 1):
            r[order[m]] = (k + j) / 2 + 1
        k = j + 1
    return r


def pearson(a, b):
    ma, mb = st.mean(a), st.mean(b)
    den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / den if den else float("nan")


def spearman(a, b):
    return pearson(ranks(a), ranks(b))


def partial_spearman(a, b, z):
    """Spearman's rho between a and b with z held constant (partial correlation of the ranks)."""
    ra, rb, rz = ranks(a), ranks(b), ranks(z)
    ab, az, bz = pearson(ra, rb), pearson(ra, rz), pearson(rb, rz)
    den = ((1 - az * az) * (1 - bz * bz)) ** 0.5
    return (ab - az * bz) / den if den else float("nan")


def _unit(r):
    """Ranks centred and scaled to unit length: the dot product of two such lists is their Pearson correlation, and
    with a shuffled list of ranks in place of one of them it still is (a shuffle keeps the mean and the spread)."""
    m = st.mean(r)
    den = sum((x - m) ** 2 for x in r) ** 0.5
    return [(x - m) / den for x in r] if den else None


def perm_p(a, b, n=10000, seed=1, z=None):
    """Two-sided permutation p-value for Spearman's rho (partial rho given z: a is shuffled).

    Shuffling a list shuffles its ranks the same way, so the ranks are taken once and each shuffle costs a dot product
    (the leave-one-out runs below need a few hundred thousand shuffles a build). Same shuffles, same p as recomputing
    the correlation from the values each time."""
    rng = random.Random(seed)
    ra, ub = ranks(a), _unit(ranks(b))
    ua = _unit(ra)
    if ua is None or ub is None:
        return float("nan")
    if z is not None:
        uz = _unit(ranks(z))
        if uz is None:
            return float("nan")
        bz = sum(x * y for x, y in zip(ub, uz))
        if 1 - bz * bz <= 0:
            return float("nan")
        obs = abs(partial_spearman(a, b, z))
        if obs != obs:  # undefined (a or b in the same rank order as z): no p-value, never 0
            return float("nan")
        # with `a` shuffled: rho(a,b) = s.ub and rho(a,z) = s.uz for the shuffled unit ranks s
        s, hits = list(ua), 0
        for _ in range(n):
            rng.shuffle(s)
            ab = sum(x * y for x, y in zip(s, ub))
            az = sum(x * y for x, y in zip(s, uz))
            den = ((1 - az * az) * (1 - bz * bz)) ** 0.5
            if den and abs((ab - az * bz) / den) >= obs - 1e-12:
                hits += 1
        return hits / n
    obs = abs(spearman(a, b))
    s, hits = list(ub), 0
    for _ in range(n):
        rng.shuffle(s)
        if abs(sum(x * y for x, y in zip(ua, s))) >= obs - 1e-12:
            hits += 1
    return hits / n


def boot_ci(a, b, n=3000, seed=1, z=None):
    """95% bootstrap interval for Spearman's rho, or partial rho given z (resampling brokers)."""
    rng = random.Random(seed)
    idx = range(len(a))
    vals = []
    for _ in range(n):
        s = [rng.choice(idx) for _ in idx]
        x, y = [a[i] for i in s], [b[i] for i in s]
        if z is None:
            if len(set(x)) > 1 and len(set(y)) > 1:
                vals.append(spearman(x, y))
            continue
        w = [z[i] for i in s]
        r = partial_spearman(x, y, w) if min(len(set(x)), len(set(y)), len(set(w))) > 1 else float("nan")
        if r == r:  # skip degenerate resamples (nan)
            vals.append(r)
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals))]


def test(a, b, z=None):
    """Everything a results table needs for one correlation; with z, the partial correlation given z."""
    if len(a) < 4:
        return None
    rho = spearman(a, b) if z is None else partial_spearman(a, b, z)
    if rho != rho:  # one side does not vary (or is in the control's rank order): no test, rather than NaN in site.json
        return None
    try:
        lo, hi = boot_ci(a, b, z=z)
    except IndexError:  # every resample was degenerate
        return None
    p = perm_p(a, b, n=SHUFFLES, z=z)
    if p != p:
        return None
    return {"rho": round(rho, 3), "p": round(p, 3), "lo": round(lo, 3), "hi": round(hi, 3), "n": len(a)}


def without_each(a, b, z=None):
    """[(rho, p)] with each broker left out in turn: does one broker carry the result? (10,000 shuffles each: a screen;
    build_site.py re-runs the ones that matter at full length)"""
    out = []
    for i in range(len(a)):
        x, y = a[:i] + a[i + 1:], b[:i] + b[i + 1:]
        w = None if z is None else z[:i] + z[i + 1:]
        rho = spearman(x, y) if w is None else partial_spearman(x, y, w)
        out.append((rho, perm_p(x, y, z=w)))
    return out


def holm(ps, alpha=0.05):
    """Which of several p-values still count when all the tests are allowed for (Holm's step-down rule): the smallest
    must be under alpha / m, the next under alpha / (m - 1), and so on, stopping at the first that fails."""
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    keep = [False] * len(ps)
    for k, i in enumerate(order):
        if not ps[i] < alpha / (len(ps) - k):
            break
        keep[i] = True
    return keep
