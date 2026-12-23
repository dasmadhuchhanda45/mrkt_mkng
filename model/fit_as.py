"""Model 3: Avellaneda-Stoikov inputs, in the units strategy.rs uses
(fractional prices, time in ns).

sigma  Volatility of log mid per sqrt(ns). Three estimates per day:
         tick: sum of squared log-mid changes at every best-price change / session
               length (what the strategy's RollingVol measures; inflated by bid-ask bounce)
         1s, 60s: the same on mids sampled every 1 s / 60 s (closer to true volatility)
kappa  A-S order-arrival decay: lambda(delta) = A exp(-kappa delta), delta the
       fractional distance from mid that an aggressive order reaches. Fitted by
       least squares on log lambda over 0.5 to 5 ticks.
gamma  Risk aversion is a preference, not a property of the data. Reported:
       the value at which the inventory shift at max inventory, at the open, equals
       the A-S half-spread (a common sizing rule), plus the quotes each gamma gives.
Writes results/as.json.
"""
import json
import os

import numpy as np

import common as C

T_NS = (C.SESSION_END_NS - C.SESSION_START_NS)  # 21,600 s in ns


def load_days():
    days = sorted(f[:-4] for f in os.listdir(C.FEATURES) if f.endswith(".npz"))
    return [d for d in days if C.TRAIN_START <= C.parse_day(d) <= C.TRAIN_END]


def sampled(t, m, step, T):
    grid = np.arange(0, T, step)
    i = np.searchsorted(t, grid, side="right") - 1
    ok = i >= 0
    return m[i[ok]]


def main():
    days = load_days()
    T_s = T_NS / 1e9
    sig = {"tick": [], "1s": [], "60s": []}
    depth_counts = None
    grid_ticks = np.arange(0.5, 5.01, 0.5)
    total_time = 0.0
    mids = []
    tick = 10
    for d in days:
        z = np.load(os.path.join(C.FEATURES, f"{d}.npz"))
        tick = int(z["tick"])
        t, m = z["m_t"], z["m_mid"]
        lm = np.log(m)
        sig["tick"].append(np.sum(np.diff(lm) ** 2) / T_NS)
        for k, step in (("1s", 1.0), ("60s", 60.0)):
            s = np.log(sampled(t, m, step, T_s))
            sig[k].append(np.sum(np.diff(s) ** 2) / T_NS)
        mids.append(np.median(m))
        a_mid, a_worst = z["a_mid"], z["a_worst"]
        ok = a_worst > 0
        dist_ticks = np.abs(a_worst[ok] - a_mid[ok]) / tick
        c = np.array([(dist_ticks >= g).sum() for g in grid_ticks], float)
        depth_counts = c if depth_counts is None else depth_counts + c
        total_time += T_s
    mid_paise = float(np.median(mids))
    tick_frac = tick / mid_paise
    sigma = {k: float(np.sqrt(np.median(v))) for k, v in sig.items()}
    sigma_daily_pct = {k: float(np.sqrt(np.median(v) * T_NS) * 100) for k, v in sig.items()}
    lam = depth_counts / total_time  # events per second reaching >= delta
    delta = grid_ticks * tick_frac
    good = lam > 0
    slope, logA = np.polyfit(delta[good], np.log(lam[good]), 1)
    kappa = float(-slope)
    A = float(np.exp(logA))

    # gamma by the sizing rule, using the 1 s volatility
    s2 = sigma["1s"] ** 2
    qmax = C.HARDCODED["max_inventory"]
    T = C.HARDCODED["t_session_ns"]

    def quotes(g):
        var_h = s2 * T
        half = (g * var_h + (2 / g) * np.log(1 + g / kappa)) / 2
        shift = qmax * g * var_h
        return half, shift

    gs = np.logspace(-4, 2, 2001)
    diff = np.array([quotes(g)[1] - quotes(g)[0] for g in gs])
    g_rule = float(gs[np.argmin(np.abs(diff))])
    table = []
    for g in sorted({1e-3, 1e-2, 0.03, 0.1, 0.3, 1.0, round(g_rule, 4)}):
        half, shift = quotes(g)
        table.append({"gamma": g, "half_spread_ticks": float(half / tick_frac),
                      "shift_at_max_inventory_ticks": float(shift / tick_frac),
                      "shift_per_share_ticks": float(shift / qmax / tick_frac)})
    out = {
        "days": len(days), "tick_paise": tick, "median_mid_rupees": mid_paise / 100, "tick_fraction": tick_frac,
        "sigma_per_sqrt_ns": sigma, "sigma_daily_percent": sigma_daily_pct,
        "sigma_per_day_list_1s": [float(np.sqrt(v)) for v in sig["1s"]],
        "kappa": kappa, "A_per_s": A,
        "arrival_curve": [{"ticks": float(g), "delta": float(dl), "lambda_per_s": float(l)} for g, dl, l in zip(grid_ticks, delta, lam)],
        "gamma_rule": g_rule, "gamma_table": table,
    }
    json.dump(out, open(os.path.join(C.RESULTS, "as.json"), "w"), indent=1)
    print(f"days={len(days)} tick={tick} paise mid=Rs{mid_paise/100:.1f} tick={tick_frac:.2e} of price")
    print("sigma per sqrt(ns):", {k: f"{v:.3g}" for k, v in sigma.items()}, "daily %:", {k: f"{v:.2f}" for k, v in sigma_daily_pct.items()})
    print(f"kappa={kappa:.0f} A={A:.2f}/s  arrival per s at 0.5..5 ticks: {np.round(lam, 3)}")
    print(f"gamma by sizing rule={g_rule:.4g}")
    for r in table:
        print(f"  gamma={r['gamma']:<8g} half-spread={r['half_spread_ticks']:.2f} ticks  shift at {qmax} sh={r['shift_at_max_inventory_ticks']:.2f} ticks")


if __name__ == "__main__":
    main()
