"""Model 1: Hawkes processes, maximum likelihood.

lambda(t) = mu + alpha * sum_{t_i < t} exp(-beta (t - t_i))   (seconds)
Each trading day is a separate realisation on [0, T] (09:15-15:15, T = 21,600 s):
the recursion restarts every morning, so nothing excites across the overnight gap.
NLL per day = mu T + (alpha/beta) sum_i (1 - exp(-beta (T - t_i))) - sum_i log(mu + alpha A_i),
A_1 = 0, A_i = exp(-beta dt_i) (1 + A_{i-1}). Exact gradient; L-BFGS-B over
log-parameters with the stationarity constraint alpha/beta < 1; several starts.

Fits, per event type (buy, sell, cancel; and bbo/book for comparison with the
strategy's combined process): pooled over all training days, and per day
(to show how stable the parameters are). Writes results/hawkes.json.
"""
import json
import os
import sys

import numpy as np
from numba import njit
from scipy.optimize import minimize

import common as C

T_DAY = (C.SESSION_END_NS - C.SESSION_START_NS) / 1e9
KINDS = {"buy": 0, "sell": 1, "cancel": 2, "bbo": 3, "book": 4}


@njit(cache=True)
def nll_grad(mu, alpha, beta, t, starts, T):
    """Total NLL and gradient over days; t concatenated, starts[d]..starts[d+1] is day d."""
    f = 0.0
    gmu = 0.0; ga = 0.0; gb = 0.0
    nd = len(starts) - 1
    for d in range(nd):
        A = 0.0; dA = 0.0  # A and dA/dbeta
        prev = 0.0
        for i in range(starts[d], starts[d + 1]):
            ti = t[i]
            if i > starts[d]:
                dt = ti - prev
                e = np.exp(-beta * dt)
                dA = e * (dA - dt * (1.0 + A))
                A = e * (1.0 + A)
            lam = mu + alpha * A
            f -= np.log(lam)
            gmu -= 1.0 / lam
            ga -= A / lam
            gb -= alpha * dA / lam
            # compensator term
            r = T - ti
            er = np.exp(-beta * r)
            f += alpha / beta * (1.0 - er)
            ga += (1.0 - er) / beta
            gb += alpha * (-(1.0 - er) / beta ** 2 + r * er / beta)
            prev = ti
        f += mu * T
        gmu += T
    return f, gmu, ga, gb


def fit(t, starts, T=T_DAY, inits=None):
    n = len(t)
    rate = n / (T * (len(starts) - 1))
    best = None

    def obj(x):
        mu, br, beta = np.exp(x[0]), 1.0 / (1.0 + np.exp(-x[1])), np.exp(x[2])  # br = alpha/beta in (0, 1)
        alpha = br * beta
        f, gmu, ga, gb = nll_grad(mu, alpha, beta, t, starts, T)
        # chain rule to (log mu, logit br, log beta)
        dbr = br * (1 - br)
        g = np.array([gmu * mu, ga * beta * dbr, (ga * br + gb) * beta])
        return f, g

    if inits is None:
        inits = [(rate * (1 - br0), br0, beta0) for br0 in (0.3, 0.6, 0.85) for beta0 in (0.5, 5.0, 50.0, 500.0, 5000.0)]
    for mu0, br0, beta0 in inits:
            x0 = np.array([np.log(mu0), np.log(br0 / (1 - br0)), np.log(beta0)])
            r = minimize(obj, x0, jac=True, method="L-BFGS-B", bounds=[(-20, 12), (-12, 12), (-8, 15)], options={"maxiter": 2000, "ftol": 1e-13, "gtol": 1e-8})
            if np.isfinite(r.fun) and (best is None or r.fun < best.fun):
                best = r
    mu, br, beta = np.exp(best.x[0]), 1 / (1 + np.exp(-best.x[1])), np.exp(best.x[2])
    alpha = br * beta
    k = len(starts) - 1
    # Poisson benchmark (alpha = 0) for a likelihood-ratio comparison
    nll_pois = rate * T * k - n * np.log(rate)
    return {
        "mu": mu, "alpha": alpha, "beta": beta, "branching_ratio": br,
        "mean_intensity": mu / (1 - br), "empirical_rate": rate, "events": int(n), "days": k,
        "nll": float(best.fun), "nll_poisson": float(nll_pois), "converged": bool(best.success),
        "decay_half_life_s": float(np.log(2) / beta),
    }


def time_rescaling_ks(t, starts, p, T=T_DAY):
    """Residual check: compensator increments should be Exp(1) if the model is right."""
    mu, alpha, beta = p["mu"], p["alpha"], p["beta"]
    res = []
    for d in range(len(starts) - 1):
        x = t[starts[d]:starts[d + 1]]
        if len(x) < 2:
            continue
        A = 0.0
        L_prev = 0.0
        prev = 0.0
        S = 0.0  # sum of exp(-beta (t - t_j)) over past events, at current time
        out = np.empty(len(x))
        comp_prev = 0.0
        # compensator at t: mu t + (alpha/beta) sum_j (1 - exp(-beta (t - t_j)))
        cnt = 0
        for i, ti in enumerate(x):
            S = S * np.exp(-beta * (ti - prev)) if i else 0.0
            comp = mu * ti + alpha / beta * (cnt - S)
            out[i] = comp - comp_prev
            comp_prev = comp
            S += 1.0
            cnt += 1
            prev = ti
        res.append(out[1:])
    r = np.concatenate(res)
    from scipy.stats import kstest
    k = kstest(r, "expon")
    return {"ks_stat": float(k.statistic), "mean_residual": float(r.mean())}


def load(kind_id):
    days = sorted(f[:-4] for f in os.listdir(C.FEATURES) if f.endswith(".npz"))
    days = [d for d in days if C.TRAIN_START <= C.parse_day(d) <= C.TRAIN_END]
    ts, starts = [], [0]
    per_day = []
    for d in days:
        z = np.load(os.path.join(C.FEATURES, f"{d}.npz"))
        x = np.sort(z["ev_t"][z["ev_k"] == kind_id])
        ts.append(x)
        starts.append(starts[-1] + len(x))
        per_day.append((d, x))
    return days, np.concatenate(ts), np.array(starts, np.int64), per_day


def _daily(args):
    name, d, x = args
    r = fit(x, np.array([0, len(x)], np.int64))
    return {"day": d, **{k: r[k] for k in ("mu", "alpha", "beta", "branching_ratio", "empirical_rate", "converged")}}


if __name__ == "__main__":
    from concurrent.futures import ProcessPoolExecutor
    kinds = sys.argv[1:] or list(KINDS)
    out_path = os.path.join(C.RESULTS, "hawkes.json")
    out = json.load(open(out_path)) if os.path.exists(out_path) else {}
    for name in kinds:
        days, t, starts, per_day = load(KINDS[name])
        with ProcessPoolExecutor(int(os.environ.get("WORKERS", "20"))) as ex:
            daily = list(ex.map(_daily, [(name, d, x) for d, x in per_day]))
        med = lambda k: float(np.median([x[k] for x in daily]))
        inits = [(med("mu"), min(med("branching_ratio"), 0.99), med("beta"))]
        inits += [(med("mu"), 0.5, b) for b in (med("beta") / 10, med("beta") * 10, 1.0, 10.0)]
        pooled = fit(t, starts, inits=inits)
        pooled.update(time_rescaling_ks(t, starts, pooled))
        out[name] = {"pooled": pooled, "daily": daily}
        b = np.array([x["beta"] for x in daily]); br = np.array([x["branching_ratio"] for x in daily]); mu = np.array([x["mu"] for x in daily])
        print(f"{name:7s} pooled mu={pooled['mu']:.4g}/s alpha={pooled['alpha']:.4g}/s beta={pooled['beta']:.4g}/s "
              f"n={pooled['branching_ratio']:.3f} rate={pooled['empirical_rate']:.2f}/s half-life={pooled['decay_half_life_s']*1e3:.3f} ms "
              f"KS={pooled['ks_stat']:.3f} | daily beta p10/50/90={np.percentile(b,[10,50,90]).round(1)} n p10/50/90={np.percentile(br,[10,50,90]).round(3)} "
              f"mu p10/50/90={np.percentile(mu,[10,50,90]).round(3)}", flush=True)
        json.dump(out, open(out_path, "w"), indent=1)
