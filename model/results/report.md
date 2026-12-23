# Calibrated vs hard-coded parameters (RELIANCE EQ, NSE CM)

Training: 4 trading days (03 Nov 2025, 04 Nov 2025, 06 Nov 2025, 07 Nov 2025), continuous session 09:15 to 15:15 IST. Queue model tested out-of-sample on the last day.

| Parameter | Hard-coded (strategy.rs) | Calibrated | Unit | Verdict | Note |
|---|---|---|---|---|---|
| Hawkes mu (combined) | 1e-09 | 6.469e-09 | per ns | larger x6.5 | strategy's process: book events that change the best bid/ask |
| Hawkes alpha (combined) | 4e-10 | 4.749e-06 | per ns | larger x11,872.8 |  |
| Hawkes beta (combined) | 2e-09 | 8.556e-06 | per ns | larger x4,278.1 |  |
| Hawkes alpha/beta | 0.2 | 0.555 |  | larger x2.8 | branching ratio |
| kappa (A-S) | 2000 | 1.934e+04 | 1/fraction of price | larger x9.7 |  |
| sigma floor | 2.1e-09 | 2.123e-09 | per sqrt(ns) | similar | strategy estimates sigma live; this is its floor |
| gamma (A-S) | 0.1 | 0.0103 |  | smaller x9.7 | preference; calibrated value from the sizing rule |
| tick | 0.05 | 0.1 | rupees | similar | fallback only; strategy reads the tick from refdata |

## Hawkes processes (per second, pooled MLE)

| Events | mu | alpha | beta | alpha/beta | half-life | mean rate | KS | daily beta p10 / p50 / p90 |
|---|---|---|---|---|---|---|---|---|
| buy | 1.34 | 39.03 | 71.97 | 0.542 | 9.63 ms | 2.92 | 0.071 | 59 / 78 / 3338 |
| sell | 0.845 | 58.42 | 98.57 | 0.593 | 7.03 ms | 2.07 | 0.118 | 83 / 587 / 4068 |
| cancel | 9.33 | 5576 | 8329 | 0.669 | 0.08 ms | 28.22 | 0.048 | 7895 / 8462 / 8712 |
| bbo | 6.47 | 4749 | 8556 | 0.555 | 0.08 ms | 14.54 | 0.201 | 6036 / 9267 / 12070 |
| book | 20.3 | 9347 | 1.16e+04 | 0.806 | 0.06 ms | 104.67 | 0.037 | 10964 / 11799 / 11995 |

## Queue fill model, P = 1/(1+exp(-(b0 + b1 q/Q + b2 ln Q + b3 (q/Q) ln Q)))

| Label / orders | n | fill rate | b0 | b1 | b2 | b3 | held-out AUC | held-out log-loss (vs constant) | q=0 fill rate |
|---|---|---|---|---|---|---|---|---|---|
| reference/all | 1,720,774 | 0.093 | 6.226 | -3.495 | -1.397 | 0.665 | 0.726 | 0.2261 (0.2575) | 0.503 |
| reference/near_touch | 200,358 | 0.494 | 3.399 | -0.692 | -0.660 | 0.213 | 0.658 | 0.6595 (0.6982) | 0.574 |
| horizon/all | 340,756 | 0.392 | 5.688 | 1.144 | -0.773 | -0.319 | 0.866 | 0.4358 (0.6418) | 0.932 |
| horizon/near_touch | 100,866 | 0.972 | 8.183 | -0.998 | -0.724 | 0.114 | 0.740 | 0.1482 (0.1598) | 0.995 |

## Avellaneda-Stoikov

- Tick 10 paise = 6.72e-05 of the median mid Rs 1488.3.
- sigma per sqrt(ns): tick 2.82e-09, 1 s 2.12e-09, 60 s 1.94e-09 (daily 1.31% / 0.99% / 0.90%).
- Arrival curve lambda(delta) = A exp(-kappa delta): A = 9.02/s, kappa = 19337.

| gamma | A-S half-spread (ticks) | reservation shift at 50 shares, open (ticks) |
|---|---|---|
| 0.001 | 0.77 | 0.08 |
| 0.01 | 0.78 | 0.75 |
| 0.0103 | 0.78 | 0.78 |
| 0.03 | 0.79 | 2.26 |
| 0.1 | 0.85 | 7.55 |
| 0.3 | 1.00 | 22.64 |
| 1 | 1.52 | 75.48 |

Spread term alone at gamma = 0.1: hard-coded kappa gives a half-spread of 7.4 ticks; calibrated kappa gives 0.77 ticks.
