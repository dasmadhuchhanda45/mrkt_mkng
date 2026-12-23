"""Model 2: kinetic queue fill-probability model (logistic regression).

Features at the moment a passive order enters the book:
  x1 = q/Q (relative queue position), x2 = ln Q (depth), x3 = x1 * ln Q (interaction)
  P(fill) = 1 / (1 + exp(-(b0 + b1 x1 + b2 x2 + b3 x3)))

Two label definitions (replay.py gives each order's first outcome and its time):
  reference   fill vs cancel, resolved orders only (the KineticHawkes definition:
              P(fill before cancel)); censored and still-open orders dropped
  horizon     filled within H seconds (default 60). Orders cancelled or censored
              before H without a fill are dropped (we never learn what would have
              happened); orders still unfilled at H are 0
Any fill, partial or full, counts as a fill.
Front-of-queue orders (q = 0) are excluded, as in the reference; at inference the
guard P = 1 at q = 0 applies, and its empirical rate is reported here.

Two populations: all passive orders (the reference), and the ones the strategy
would place: at the best price or improving it by up to one tick (dist >= 0).

Chronological split: train on all training days but the last, test on the last;
then refit on all of them for the final coefficients. Writes results/queue.json.
"""
import json
import os

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, roc_auc_score

import common as C

H = float(os.environ.get("FILL_HORIZON_S", "60"))


def load_days():
    days = sorted(f[:-4] for f in os.listdir(C.FEATURES) if f.endswith(".npz"))
    return [d for d in days if C.TRAIN_START <= C.parse_day(d) <= C.TRAIN_END]


def samples(day, label, population):
    z = np.load(os.path.join(C.FEATURES, f"{day}.npz"))
    q, Q, out, t, tout, dist = z["q_q"], z["q_Q"], z["q_out"], z["q_t"], z["q_tout"], z["q_dist"]
    keep = np.ones(len(q), bool)
    if population == "near_touch":
        keep &= dist >= 0
    if label == "reference":
        keep &= out <= 1
        y = out == 0
    else:
        filled_in_h = (out == 0) & (tout - t <= H)
        dropped = (out != 0) & (out != 3) & (tout - t < H)  # cancelled / lost priority before H
        not_long_enough = (out == 3) & (tout - t < H)      # session ended before H
        keep &= ~dropped & ~not_long_enough
        y = filled_in_h
    front = keep & (q == 0)
    keep &= q > 0
    x1 = q[keep] / Q[keep]
    x2 = np.log(Q[keep])
    X = np.column_stack([x1, x2, x1 * x2])
    return X, y[keep].astype(np.int8), (int(front.sum()), int(y[front].sum()))


def stack(days, label, population):
    Xs, ys, fr = [], [], [0, 0]
    for d in days:
        X, y, (nf, nff) = samples(d, label, population)
        Xs.append(X); ys.append(y); fr[0] += nf; fr[1] += nff
    return np.vstack(Xs), np.concatenate(ys), fr


def calib_table(p, y, bins=10):
    edges = np.quantile(p, np.linspace(0, 1, bins + 1))
    idx = np.clip(np.searchsorted(edges, p, side="right") - 1, 0, bins - 1)
    return [{"p_mean": float(p[idx == b].mean()), "fill_rate": float(y[idx == b].mean()), "n": int((idx == b).sum())} for b in range(bins) if (idx == b).any()]


def fit_one(days, label, population):
    train, test = days[:-1], days[-1:]
    res = {"label": label, "population": population, "horizon_s": H if label == "horizon" else None}
    if train and test:
        Xtr, ytr, _ = stack(train, label, population)
        Xte, yte, _ = stack(test, label, population)
        m = LogisticRegression(C=1.0, max_iter=2000).fit(Xtr, ytr)
        p = m.predict_proba(Xte)[:, 1]
        base = np.full_like(p, ytr.mean())
        res["out_of_sample"] = {
            "train_days": len(train), "test_days": len(test), "n_train": int(len(ytr)), "n_test": int(len(yte)),
            "test_fill_rate": float(yte.mean()), "log_loss": float(log_loss(yte, p)), "log_loss_constant": float(log_loss(yte, base)),
            "auc": float(roc_auc_score(yte, p)), "calibration": calib_table(p, yte),
            "coef_train": [float(m.intercept_[0])] + [float(c) for c in m.coef_[0]],
        }
    X, y, (nf, nff) = stack(days, label, population)
    m = LogisticRegression(C=1.0, max_iter=2000).fit(X, y)
    b = [float(m.intercept_[0])] + [float(c) for c in m.coef_[0]]
    res.update({"days": len(days), "n": int(len(y)), "fill_rate": float(y.mean()), "coef": b,
                "front_of_queue": {"n": nf, "fill_rate": (nff / nf) if nf else None}})
    # what the model says for typical queue states (Q = level size incl. our order)
    grid = []
    for Qv in (100, 500, 1000, 3000, 10000):
        for frac in (0.1, 0.5, 0.9):
            x1, x2 = frac, np.log(Qv)
            z = b[0] + b[1] * x1 + b[2] * x2 + b[3] * x1 * x2
            grid.append({"Q": Qv, "q_over_Q": frac, "p_fill": float(1 / (1 + np.exp(-z)))})
    res["grid"] = grid
    return res


if __name__ == "__main__":
    days = load_days()
    out = {}
    for label in ("reference", "horizon"):
        for pop in ("all", "near_touch"):
            r = fit_one(days, label, pop)
            out[f"{label}/{pop}"] = r
            oos = r.get("out_of_sample", {})
            print(f"{label:9s} {pop:10s} n={r['n']:,} fill={r['fill_rate']:.3f} b={np.round(r['coef'],3)} "
                  f"| OOS AUC={oos.get('auc', float('nan')):.3f} logloss={oos.get('log_loss', float('nan')):.4f} vs const {oos.get('log_loss_constant', float('nan')):.4f} "
                  f"| q=0 fill rate={r['front_of_queue']['fill_rate']}", flush=True)
    json.dump(out, open(os.path.join(C.RESULTS, "queue.json"), "w"), indent=1)
