"""Small statistics toolkit: Student t distribution, confidence intervals, Welch's t-test. Standard library only."""
import math


def _betacf(a, b, x):
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 500):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return h


def betainc(a, b, x):
    """Regularised incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_front = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    front = math.exp(ln_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_cdf(t, df):
    """P(T <= t) for Student's t with df degrees of freedom (df may be fractional)."""
    x = df / (df + t * t)
    tail = 0.5 * betainc(df / 2.0, 0.5, x)       # P(T > |t|)
    return 1.0 - tail if t > 0 else tail


def t_two_sided_p(t, df):
    """P(|T| >= |t|)."""
    return betainc(df / 2.0, 0.5, df / (df + t * t))


def t_quantile(p, df):
    """The t value with P(T <= t) = p (0 < p < 1), by bisection on the CDF."""
    if not 0.0 < p < 1.0:
        raise ValueError("p must be in (0, 1)")
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -t_quantile(1.0 - p, df)
    lo, hi = 0.0, 1.0
    while t_cdf(hi, df) < p:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def mean(xs):
    return sum(xs) / len(xs)


def stdev(xs):
    """Sample standard deviation (n - 1); 0 for fewer than two values."""
    n = len(xs)
    if n < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))


def summarize(xs, level=0.95):
    """n, mean, sd and the two-sided confidence interval of the mean (None when n < 2)."""
    n = len(xs)
    out = {"n": n, "mean": mean(xs) if n else None, "sd": stdev(xs) if n else None, "ci": None, "ci_halfwidth": None}
    if n >= 2:
        h = t_quantile(0.5 + level / 2.0, n - 1) * out["sd"] / math.sqrt(n)
        out["ci_halfwidth"] = h
        out["ci"] = [out["mean"] - h, out["mean"] + h]
    return out


def welch(a, b, level=0.95):
    """Compares two samples (mean a - mean b). Needs at least two values on each side, else returns None.

    Returns the difference, its confidence interval, Welch's t, the Welch-Satterthwaite degrees of freedom and the
    two-sided p-value. With zero variance on both sides the t-test is degenerate: p is 1 when the means are equal and 0
    when they differ, and "degenerate" is set.
    """
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        return None
    ma, mb = mean(a), mean(b)
    va, vb = stdev(a) ** 2 / na, stdev(b) ** 2 / nb
    diff = ma - mb
    se2 = va + vb
    if se2 == 0.0:
        return {"diff": diff, "ci": [diff, diff], "t": 0.0 if diff == 0 else math.inf, "df": na + nb - 2,
                "p": 1.0 if diff == 0 else 0.0, "degenerate": True}
    se = math.sqrt(se2)
    df = se2 ** 2 / ((va ** 2 / (na - 1)) + (vb ** 2 / (nb - 1)))
    t = diff / se
    h = t_quantile(0.5 + level / 2.0, df) * se
    return {"diff": diff, "ci": [diff - h, diff + h], "t": t, "df": df, "p": t_two_sided_p(t, df), "degenerate": False}


def describe_significance(p):
    """A plain statement of what a two-sided p-value supports."""
    if p < 0.01:
        return "strong evidence of a difference"
    if p < 0.05:
        return "evidence of a difference"
    return "not distinguishable from run-to-run variation"
