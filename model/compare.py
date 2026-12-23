"""Step 4: compare calibrated parameters with the hard-coded values in
my-strategy/src/strategy.rs and write results/params.json and results/report.md.
"Similar" = within a factor of 2."""
import json
import os

import numpy as np

import common as C

R = C.RESULTS
hk = json.load(open(os.path.join(R, "hawkes.json")))
qm = json.load(open(os.path.join(R, "queue.json")))
asm = json.load(open(os.path.join(R, "as.json")))
H = C.HARDCODED
NS = 1e-9


def verdict(a, b):
    r = a / b if b else float("inf")
    return ("similar" if 0.5 <= r <= 2 else f"{'larger' if r > 1 else 'smaller'} x{max(r, 1 / r):,.1f}"), r


rows = []


def add(name, hard, cal, unit, note=""):
    v, _ = verdict(cal, hard)
    rows.append((name, hard, cal, unit, v, note))


bbo = hk["bbo"]["pooled"]
add("Hawkes mu (combined)", H["mu_per_ns"], bbo["mu"] * NS, "per ns", "strategy's process: book events that change the best bid/ask")
add("Hawkes alpha (combined)", H["alpha_per_ns"], bbo["alpha"] * NS, "per ns", "")
add("Hawkes beta (combined)", H["beta_per_ns"], bbo["beta"] * NS, "per ns", "")
add("Hawkes alpha/beta", H["alpha_per_ns"] / H["beta_per_ns"], bbo["branching_ratio"], "", "branching ratio")
add("kappa (A-S)", H["kappa"], asm["kappa"], "1/fraction of price", "")
add("sigma floor", H["sigma_floor_per_sqrt_ns"], asm["sigma_per_sqrt_ns"]["1s"], "per sqrt(ns)", "strategy estimates sigma live; this is its floor")
add("gamma (A-S)", H["gamma"], asm["gamma_rule"], "", "preference; calibrated value from the sizing rule")
add("tick", H["default_tick_rupees"], asm["tick_paise"] / 100, "rupees", "fallback only; strategy reads the tick from refdata")

params = {
    "hawkes_per_s": {k: {x: hk[k]["pooled"][x] for x in ("mu", "alpha", "beta", "branching_ratio", "empirical_rate", "ks_stat")} for k in hk},
    "hawkes_combined_per_ns_for_strategy": {"mu": bbo["mu"] * NS, "alpha": bbo["alpha"] * NS, "beta": bbo["beta"] * NS},
    "queue_logit_coef_b0_b1_b2_b3": {k: v["coef"] for k, v in qm.items()},
    "avellaneda_stoikov": {"kappa": asm["kappa"], "A_per_s": asm["A_per_s"], "sigma_per_sqrt_ns": asm["sigma_per_sqrt_ns"],
                           "gamma_sizing_rule": asm["gamma_rule"], "tick_paise": asm["tick_paise"]},
}
json.dump(params, open(os.path.join(R, "params.json"), "w"), indent=1)

L = ["# Calibrated vs hard-coded parameters (RELIANCE EQ, NSE CM)", "",
     f"Training: {asm['days']} trading days ({', '.join(d.strftime('%d %b %Y') for d in C.TRAIN_DAYS)}), continuous session 09:15 to 15:15 IST. "
     f"Queue model tested out-of-sample on the last day.", "",
     "| Parameter | Hard-coded (strategy.rs) | Calibrated | Unit | Verdict | Note |", "|---|---|---|---|---|---|"]
for n, h, c, u, v, note in rows:
    L.append(f"| {n} | {h:.4g} | {c:.4g} | {u} | {v} | {note} |")
L += ["", "## Hawkes processes (per second, pooled MLE)", "",
      "| Events | mu | alpha | beta | alpha/beta | half-life | mean rate | KS | daily beta p10 / p50 / p90 |", "|---|---|---|---|---|---|---|---|---|"]
for k, v in hk.items():
    p = v["pooled"]; b = np.percentile([x["beta"] for x in v["daily"]], [10, 50, 90])
    L.append(f"| {k} | {p['mu']:.3g} | {p['alpha']:.4g} | {p['beta']:.4g} | {p['branching_ratio']:.3f} | {np.log(2)/p['beta']*1e3:.2f} ms | {p['empirical_rate']:.2f} | {p['ks_stat']:.3f} | {b[0]:.0f} / {b[1]:.0f} / {b[2]:.0f} |")
L += ["", "## Queue fill model, P = 1/(1+exp(-(b0 + b1 q/Q + b2 ln Q + b3 (q/Q) ln Q)))", "",
      "| Label / orders | n | fill rate | b0 | b1 | b2 | b3 | held-out AUC | held-out log-loss (vs constant) | q=0 fill rate |", "|---|---|---|---|---|---|---|---|---|---|"]
for k, v in qm.items():
    o = v.get("out_of_sample", {}); b = v["coef"]; f = v["front_of_queue"]["fill_rate"]
    L.append(f"| {k} | {v['n']:,} | {v['fill_rate']:.3f} | {b[0]:.3f} | {b[1]:.3f} | {b[2]:.3f} | {b[3]:.3f} | {o.get('auc', float('nan')):.3f} | {o.get('log_loss', float('nan')):.4f} ({o.get('log_loss_constant', float('nan')):.4f}) | {f if f is None else round(f, 3)} |")
L += ["", "## Avellaneda-Stoikov", "",
      f"- Tick {asm['tick_paise']} paise = {asm['tick_fraction']:.2e} of the median mid Rs {asm['median_mid_rupees']:.1f}.",
      f"- sigma per sqrt(ns): tick {asm['sigma_per_sqrt_ns']['tick']:.3g}, 1 s {asm['sigma_per_sqrt_ns']['1s']:.3g}, 60 s {asm['sigma_per_sqrt_ns']['60s']:.3g} "
      f"(daily {asm['sigma_daily_percent']['tick']:.2f}% / {asm['sigma_daily_percent']['1s']:.2f}% / {asm['sigma_daily_percent']['60s']:.2f}%).",
      f"- Arrival curve lambda(delta) = A exp(-kappa delta): A = {asm['A_per_s']:.2f}/s, kappa = {asm['kappa']:.0f}.", "",
      "| gamma | A-S half-spread (ticks) | reservation shift at 50 shares, open (ticks) |", "|---|---|---|"]
for r in asm["gamma_table"]:
    L.append(f"| {r['gamma']:g} | {r['half_spread_ticks']:.2f} | {r['shift_at_max_inventory_ticks']:.2f} |")
hs = (2 / H["gamma"]) * np.log(1 + H["gamma"] / H["kappa"]) / 2 / asm["tick_fraction"]
hs_cal = (2 / H["gamma"]) * np.log(1 + H["gamma"] / asm["kappa"]) / 2 / asm["tick_fraction"]
L += ["", f"Spread term alone at gamma = 0.1: hard-coded kappa gives a half-spread of {hs:.1f} ticks; calibrated kappa gives {hs_cal:.2f} ticks."]
open(os.path.join(R, "report.md"), "w").write("\n".join(L) + "\n")
print("\n".join(L))
