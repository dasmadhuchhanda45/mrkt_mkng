# Model calibration: RELIANCE EQ, NSE CM

Calibrates the three models behind `my-strategy/src/strategy.rs` from the 50.30 tick-by-tick recordings, and compares the results with the strategy's hard-coded values. Nothing here changes the strategy or runs a backtest.

```bash
./run_all.sh          # about 10 minutes for 4 days, most of it reading the NAS
```

| Step | Script | Output |
|---|---|---|
| 1. Pull RELIANCE's messages out of each day's stream file | `decode_tbt.py` | `data/msgs/` (deleted after step 2; `KEEP_MSGS=1` keeps them) |
| 2. Rebuild the full order book; extract events, queue samples, aggressive-order depths, mids | `replay.py` | `data/features/` |
| 3a. Hawkes MLE: buy, sell, cancel (and the strategy's combined process) | `fit_hawkes.py` | `results/hawkes.json` |
| 3b. Queue fill-probability logistic regression | `fit_queue.py` | `results/queue.json` |
| 3c. Avellaneda-Stoikov: sigma, kappa, gamma | `fit_as.py` | `results/as.json` |
| 4. Compare with strategy.rs | `compare.py` | `results/report.md`, `results/params.json` |

Training days are set in `common.py` (`TRAIN_DAYS`). Each day reads about 11 GB from the NAS and leaves about 25 MB in `data/features/`.

Definitions (details in each script's header):
- Session: 09:15 to 15:15 IST, exchange time; each day is a separate Hawkes realisation.
- Aggressive buy / sell: one event per order. An N, or a re-pricing M, that crosses an uncrossed book; or a run of trades with a zero order id at one timestamp (market orders).
- Queue samples: every passive new order. q = visible quantity ahead at its price, Q = q + its size. Labels: fill before cancel (as in the reference) and fill within 60 s.
