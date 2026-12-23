# KineticHawkes Market Making: RELIANCE (NSE CM)

Implementation spec for Claude Code. Work through the phases in order. Each phase ends with a check; do not start the next one until it passes. If a check cannot pass, stop and report what is missing. Do not work around it.

## 0. Objective and fixed rules

Reproduce the strategy logic of [KineticHawkes](https://github.com/henryyjiang/kinetichawkes) on RELIANCE (NSE cash market) with its three models: Hawkes-based spread widening, logistic-regression fill probability and an Avellaneda-Stoikov reservation price. Implement the strategy in Rust in the QTrade project at `/home/madhu/mrkt_mkng/my-strategy`. Do not introduce a different market-making model in the initial reproduction.

Data and backtesting rules (mandatory):

- Instrument: **RELIANCE, NSE CM**.
- Training: **2025-07-01 to 2025-10-30**, from the 50.30 recordings. Only **October 2025 is on the mount** (see 1.2).
- Backtesting: **always QTrade**, configured by `my-strategy/config.toml` (`venue = "NSE"`).
- Backtest only on dates after 2025-10-31. Keep validation dates (tuning) separate from final test dates.
- Never use future events to compute features or fit models.
- Never build a separate backtester or use synthetic fills to evaluate performance.
- Preserve exchange event order, nanosecond timestamps, the actual NSE tick size, quantities and session boundaries (IST).

The reference repository has no licence. Write our own code from the formulas below; do not copy its source.

## 1. Current state (verified 2026-12-23)

### 1.1 QTrade

- GitHub is not reachable from this machine. `my-strategy/Cargo.toml` takes QTrade from the NAS copy (`/nas/Quant_data/imported_repo_from_github/imported_repo_from_github/QTrade`, dev commit `0e5b660`). Read-only; never edit it.
- NSE CM backtests work: `cargo build --release`, then `./target/release/my-strategy config.toml` in `my-strategy/`. A smoke run on 2025-11-03 gave one passive fill with queue position.
- `~/.cargo/bin` may need adding to `PATH`.
- NSE docs (in the NAS copy, `qtrade/src/`): `simulator/nse_coarse_simulator/`, `src/strategy/nse_simple_demo/` and `src/feed_replay/nse_feed_replay/`. `my-strategy/docs/write_strategy.md` is MCX-oriented and out of date for NSE.

**Blocker for phase 5: the NSE runtime sends strategies only `on_book`** (plus order, fill and broadcast callbacks). It never calls `on_trade`, `on_market_event` or `on_book_all_message`, so live Hawkes intensities have no buy, sell or cancel events. Options:

1. Add NSE trade and cancel callbacks to QTrade (preferred; ask its maintainers, or patch the snapshot with the user's approval).
2. Infer events from `on_book` differences. This is unreliable and would not match the training events, so do not do it without approval.

Phases 2 to 4 can proceed meanwhile.

### 1.2 Data

| Item | Location |
|---|---|
| CM tick-by-tick | `/nas/50.30/NSE_CM/Feed_CM_StreamID_<n>_<DD_MM_YYYY>.bin` |
| Daily masters | `/nas/50.30/CONTRACT/<DD_MM_YYYY>/` (`security.txt`, `cm_contract_stream_info.csv`) |
| Broadcast (snapshots, not tick-by-tick) | `/nas/Recording_Data/NSE_BroadCastRecorder/` |

- RELIANCE EQ is token 2885, on stream 4 on 2025-10-01. Read the stream from each day's master.
- Tick-by-tick files start on **2025-10-01**. July to September were not found. Broadcast files exist for those months but cannot give queue positions. Ask the user for the missing tick data; until then train on October and say so.
- October 2025 has 19 full trading days. Exclude 02 and 22 (no data), the small Saturday files (04, 11) and the 21 October special session.
- Each stream file is about 10 to 12 GB per day. Stream it; do not load it whole.

## 2. Event dataset (Python)

Read the tick-by-tick records (new, modify, cancel, trade) with the decoder QTrade uses (`qtrade/src/decoder/nse_decoder/` in the NAS copy), ideally through a small Rust exporter that writes parquet, so training and backtest interpret the data identically. Check that trades carry both order numbers and how modifies and icebergs appear.

Build one causal event stream per trading day, continuous session only (09:15 to 15:30 IST; exclude pre-open, closing auction and closing session). Confirm the hours from the data.

| Event | Definition |
|---|---|
| `buy` | Aggressive buy **order**: all executions of one incoming buy order count once |
| `sell` | Aggressive sell order, counted the same way |
| `cancel` | Explicit cancellation of a resting order (not a removal caused by a full fill) |

The reference counts every resting-order execution as a separate market order, so one sweep counts many times. Counting once per aggressive order is our departure. If order ids cannot group executions, group same-side trades with identical exchange timestamps and document it.

Check: per-day counts of each event, no crossed book in continuous trading, trade volume reconciled against the exchange's daily volume.

## 3. Calibrate Hawkes processes (Python)

Three independent exponential Hawkes processes, maximum likelihood:

```text
lambda_j(t) = mu_j + alpha_j * sum_{t_i < t} exp(-beta_j (t - t_i)),   j = buy, sell, cancel
A_1 = 0;  A_i = exp(-beta (t_i - t_{i-1})) * (1 + A_{i-1})
NLL = mu T + (alpha/beta) * sum_i (1 - exp(-beta (T - t_i))) - sum_i log(mu + alpha A_i)
```

- Time in seconds from session open. Subtract timestamps as integer nanoseconds before converting to float.
- Each day is a separate realisation: reset the recursion, sum the NLL over days, `T` is the total session time. No overnight excitation.
- Constraints: mu, alpha, beta > 0 and alpha/beta < 1. L-BFGS-B, multiple starts with beta spanning about 1 to 10,000 /s. Check convergence and fail loudly.
- Fit **all** cancels. The reference fits every 15th cancel and then feeds every cancel to the model, which is inconsistent. `lambda_cancel` is logged only and does not affect quotes.

Online update, O(1) per event:

```text
lambda_j_new = mu_j + (lambda_j_old - mu_j) * exp(-beta_j * dt) + alpha_j * I(event == j)
lambda_total = lambda_buy + lambda_sell
baseline     = mu_buy/(1 - alpha_buy/beta_buy) + mu_sell/(1 - alpha_sell/beta_sell)
```

Save to `params/hawkes.json` with dates, event definitions and counts. Compute the baseline from the file; never hardcode it.

Check: the fit recovers known parameters on a simulated Hawkes series (unit test only); residual time-rescaling diagnostics reported; branching ratios and baseline against the empirical event rate reported.

## 4. Queue fill-probability model (Python)

Reconstruct FIFO queues from order-level events. At each new resting order: q = shares ahead, Q = total at that price including the new order.

```text
x = [q/Q, ln Q, (q/Q) ln Q]
P(fill) = 1 / (1 + exp(-(b0 + b . x)))
```

- Label 1 if the order's first outcome is a fill, 0 if it is a cancel. Orders unresolved at session end, or modified in a way that loses priority before any outcome, are dropped (not labelled 0). Verify the NSE priority rules for modifications.
- Exclude q = 0 rows from training, as the reference does. L2-regularised logistic regression (L-BFGS).
- Guards at inference: q = 0 gives 1; q >= Q, q < 0 or Q <= 0 gives 0.
- Save to `params/fill_model.json`.

Check: calibration plot and log-loss on held-out training-period days; report the q = 0 empirical fill rate next to the guard value of 1.

Known limits to report: hidden (disclosed-quantity) orders are not visible in the queue; this is P(fill before cancel), not a fill probability within a time horizon.

## 5. Strategy (Rust, QTrade)

### 5.1 Quotes

```text
r  = mid - inventory * gamma * sigma2 * (T_close - t)        # INR, shares, seconds; T_close = 15:30 IST
sigma2 = EWMA of (delta_mid)^2 / delta_t, weight 0.01        # INR^2/s; skip delta_t <= 1 us
h  = min(max_half_spread, base_spread/2 + K * max(0, lambda_total - baseline))
bid = floor_to_tick(r - h),   ask = ceil_to_tick(r + h)
bid = min(bid, best_ask - tick),   ask = max(ask, best_bid + tick)
```

This is the reference's Hawkes-adjusted half-spread, not the Avellaneda-Stoikov optimal spread. Warm-start `sigma2` from the training period.

### 5.2 Parameters

All go in a params file (`declare_params` / `apply_params`), none hardcoded.

| Parameter | Starting value | Note |
|---|---|---|
| `base_spread` | 1 tick | Read the tick from the contract master |
| `K` | 0.1 tick per excess event/s | |
| `max_half_spread` | 20 ticks | |
| `gamma` | tune | Choose by the skew in ticks it gives at max inventory at the open. Do not copy 0.05 |
| `order_size`, `max_inventory` | ask the user | Reference uses 100 and 150 shares (ratio matters for suppression) |
| `inv_one_side_frac` | 0.40 | |
| `min_fill_prob` | 0.001 | |
| `quote_interval_events` | 10,000 | Session events; configurable |
| `daily_loss_limit` (INR), `max_lambda_total`, `stale_feed_ms` | tune | Set `max_lambda_total` from a training percentile, not the reference's 20 ev/s; stale starts at 100 ms |
| `stop_quoting_before_close_s` | 1800 | |
| `flatten_time` | ask the user | Must be before the broker's intraday square-off |

**Costs come first.** QTrade charges NSE CM intraday rates (transaction charge, IPFT, SEBI fee, STT 0.025% on sells, stamp duty 0.003% on buys, GST). That is about 3.5 bps a round trip, roughly INR 0.52 at INR 1,486, or about 5 ticks of 0.10 (confirm the tick from the master). A 1-tick base spread cannot cover it, so validation sweeps for `base_spread` must include values above break-even. Anything not squared off by the end of the day is charged delivery rates, which are much higher.

### 5.3 QTrade mapping

Confirm each against the current QTrade source.

| Need | Callback or API |
|---|---|
| Aggressive buy/sell events | **Not delivered on NSE today** (see 1.1) |
| Cancel events | **Not delivered on NSE today** (see 1.1) |
| Instrument | `ctx.instruments().venue(Venue::NSE).underlying("RELIANCE").kind_is_equity().series("EQ").one()` |
| Session | `session_start = "09:15:00"`: orders before continuous trading are rejected |
| Quote decisions | `on_book` (and `on_trade` once available). Orders cannot be sent from `on_fill`, `on_order_update` or `on_stop` |
| Order state, inventory | `on_order_update`, `on_fill`, `ctx.position` |
| Passive orders | `LimitDay` with the price clamp. NSE rejects `BookOrCancel`; an order that crosses in transit fills aggressively, so count those |
| P&L and costs | `ctx.pnl()`, `FillRecord::cost`. NSE CM rates are built in |

`on_timer` is never called, so all time checks run inside market-data callbacks.

### 5.4 Order of work on each event

1. Update Hawkes intensities (and `sigma2` on the quoting interval, as the reference does).
2. Run risk checks **on every event**: daily loss, excessive intensity, stale feed, inventory, session time.
3. Every `quote_interval_events`, compute `r`, `h`, bid and ask.
4. For a new or replaced order, estimate q from the book at the target price, Q = q + size. Submit only if `P >= min_fill_prob`. Count rejections.
5. Keep at most one bid and one ask. Unchanged price: keep the order (queue priority). Changed price: cancel, wait for the acknowledgement, then place. Outstanding quantity counts toward inventory limits, so one fill can never take the position past `max_inventory`.

### 5.5 Inventory and risk behaviour

| Condition | Action |
|---|---|
| `abs(inventory) > inv_one_side_frac * max_inventory` | Quote only the reducing side |
| At `max_inventory` | Cancel the increasing side; keep the reducing side |
| Intensity too high, stale feed, or crossed/invalid book | Cancel both quotes |
| Daily loss limit | Cancel, flatten, stop for the day |
| Within `stop_quoting_before_close_s` of close | Cancel both quotes |
| `flatten_time` | Close the position with real orders through QTrade; report any residual |

The reference never flattens and cancels the reducing side at max inventory. We depart from both: a cash-market short must be covered the same day.

### 5.6 Required unit tests

Hawkes online update against direct summation; tick rounding and passive clamp; reservation-price sign for long and short; spread cap; fill-model guards; one-side suppression; each risk condition; no position past `max_inventory` with orders in flight.

Check: `cargo test` and `cargo build --release` pass; a one-day smoke run produces orders and fills, with no unexplained denials.

## 6. Backtest and validation

- Proposed split, to confirm once data availability is known: validation = November 2025, final test = December 2025.
- Set realistic order latency in both directions (the MCX value of 250 us is not evidence for NSE CM; ask the user).
- Full days only for reported results (remove `session_end`, no `max_outer_records`).
- Tune on validation dates only. Freeze parameters, then run the test dates once.

Experiments, in order:

1. Reference reproduction (quote every 10,000 events). Count events per day first: if this gives only a few quote updates, say so.
2. K = 0 (no Hawkes widening).
3. Fill gate off. Also report how often the gate rejected orders in run 1; the reference's threshold may never bind.
4. More frequent quoting, reported as a separate experiment.

Report per day: gross and net P&L after all costs, fills by side, passive and aggressive split, cancel ratio, max drawdown, max and average absolute inventory, end-of-day residual, halts, mark-outs. Report mean and spread of daily net P&L, not only the total. A losing result is a valid result; do not tune on test dates to change it.

## 7. Deliverables

```text
scripts/   build_events.py  calibrate_hawkes.py  fit_fill_model.py
params/    hawkes.json  fill_model.json  strategy.toml
my-strategy/src/   strategy.rs and modules for hawkes, fill model, quoting, risk
reports/   results.md (comparison table, departures, data limitations)
```

Include the exact commands to reproduce training and each backtest.

## 8. Ask the user; do not guess

- Order size, max inventory and daily loss limit
- Flatten time, and the brokerage rate to apply
- NSE order latency
- July to September 2025 tick-by-tick data
- Approval to change QTrade for NSE trade and cancel callbacks, or who maintains it
