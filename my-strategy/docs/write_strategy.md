# Writing a Strategy for qtrade

**The complete reference for strategy developers, and the only guide for
writing one.** For setup and a first run, start with
[GETTING_STARTED.md](GETTING_STARTED.md), then come back here.

This document assumes you have never seen this codebase before. It explains
everything a strategy can do in qtrade, everything it cannot, and every file
you have to touch to get from an empty editor to a finished backtest report.

Read Sections 1–7 before you write any code. Section 11 is a complete,
working strategy you can copy as a starting point.

---

## Table of contents

| §  | Section |
|----|---------|
| 0  | [What qtrade is, and what a "strategy" is here](#0-what-qtrade-is-and-what-a-strategy-is-here) |
| 1  | [Required language, toolchain, and how to build](#1-required-language-toolchain-and-how-to-build) |
| 2  | [Where your strategy lives](#2-where-your-strategy-lives) |
| 3  | [The `Strategy` trait — every callback qtrade offers](#3-the-strategy-trait--every-callback-qtrade-offers) |
| 4  | [`StartCtx` — resolving and subscribing to instruments](#4-startctx--resolving-and-subscribing-to-instruments) |
| 5  | [`Ctx` — everything you can read](#5-ctx--everything-you-can-read) |
| 6  | [`Ctx` — everything you can do (submit / cancel / modify)](#6-ctx--everything-you-can-do-submit--cancel--modify) |
| 7  | [Types and units — read this before you write a number](#7-types-and-units--read-this-before-you-write-a-number) |
| 8  | [Order types qtrade supports](#8-order-types-qtrade-supports) |
| 9  | [The order lifecycle — the states you will observe](#9-the-order-lifecycle--the-states-you-will-observe) |
| 10 | [Logging from your strategy](#10-logging-from-your-strategy) |
| 11 | [A complete worked example](#11-a-complete-worked-example) |
| 12 | [Running your strategy: the library entry point](#12-running-your-strategy-the-library-entry-point) |
| 13 | [The config file — every key explained](#13-the-config-file--every-key-explained) |
| 14 | [Terminal commands — running your strategy](#14-terminal-commands--running-your-strategy) |
| 15 | [Reports — the five output files and every field in them](#15-reports--the-five-output-files-and-every-field-in-them) |
| 16 | [Rules, limits, and gotchas](#16-rules-limits-and-gotchas) |
| 17 | [What does *not* exist yet](#17-what-does-not-exist-yet) |
| A  | [Appendix A — one-page cheat sheet](#appendix-a--one-page-cheat-sheet) |

---

## Quickstart — the five-minute version

Skip this if you want the full explanation (§0 onward). This is the whole
shape, nothing left out:

```rust
// src/my_strategy.rs, in your own crate (qtrade = { path = "..." } in
// Cargo.toml -- see §2)
use qtrade::{Ctx, Depth, InstrumentId, Lots, OrderType, Side, StartCtx, Strategy};

pub struct MyStrategy {
    instrument: Option<InstrumentId>,
    traded: bool,
}

impl MyStrategy {
    pub fn new() -> Self {
        Self { instrument: None, traded: false }
    }
}

impl Strategy for MyStrategy {
    fn on_start(&mut self, ctx: &mut StartCtx) {
        // 1. DEFINE + FILTER: name a real instrument by its real
        //    attributes. Panics loudly, right here, if it isn't real in
        //    today's refdata -- no silent None to forget to check.
        let id = ctx.resolve("NATURALGAS"); // front-month future, the common case
        // 2. SUBSCRIBE: only now does this instrument start sending you data.
        ctx.subscribe(id, Depth::Bbo);
        self.instrument = Some(id);
    }

    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, _seq: u64, _packet_ts: u64) {
        if self.instrument != Some(instrument) || self.traded {
            return;
        }
        let Some(book) = ctx.book(instrument) else { return };
        let Some(bid) = book.best_bid() else { return };
        // 3. TRADE.
        if ctx.submit(instrument, Side::Buy, OrderType::LimitDay(bid.price), Lots(1)).is_ok() {
            self.traded = true;
        }
    }
}
```

```rust
// src/main.rs
mod my_strategy;
use my_strategy::MyStrategy;
use std::{path::Path, process::ExitCode};

fn main() -> ExitCode {
    let config = std::env::args().nth(1).expect("usage: my-strategy <config.toml>");
    match qtrade::run_backtest(Path::new(&config), MyStrategy::new()) {
        Ok(_) => ExitCode::SUCCESS,
        Err(e) => { eprintln!("{e}"); ExitCode::FAILURE }
    }
}
```

```bash
cargo run --release -- configs/your_config.toml
```

That's a complete strategy: define/filter an instrument, subscribe, trade
once, stop. Everything below explains each piece in depth, what else you can
ask for (Options, specific strikes, several instruments of different kinds
in one strategy — see §4), and what else is available (reading the book,
P&L, cancel/modify, logging).

---

## 0. What qtrade is, and what a "strategy" is here

qtrade is a **backtester for MCX commodity futures**. It replays a real
recorded MCX market-data capture file — the exact bytes the exchange sent that
day — rebuilds the order book from those bytes, and hands your strategy the
same view of the market a live system would have had, at the same moments.

When your strategy places an order, that order goes to a **simulated
exchange** built into qtrade. The simulator holds your order in the real book
it just rebuilt, gives it a real place in the queue behind the orders that
were genuinely resting ahead of it, and fills it only when real market
activity would actually have filled it.

**A strategy in qtrade is one Rust struct.** It holds whatever state you want,
and it implements one trait — `Strategy`. qtrade calls your methods when
things happen (the book moved, a trade printed, your order filled), and you
call methods on a context object (`Ctx`) to look at the market and to place,
change, or cancel orders.

That is the whole model:

```
   recorded MCX capture file
             |
             v
   [ decoder ] --> [ book builder ] --> [ Cache ]
                                           |
                                           |  on_book / on_trade
                                           v
                                    +--------------+
                                    | YOUR STRATEGY|
                                    +--------------+
                                           |
                                           |  ctx.submit / cancel / modify
                                           v
                                  [ ExecutionEngine ]  <- local risk gates
                                           |
                                           v
                                  [ SimExchange ]      <- queue, matching, latency
                                           |
                                           |  on_fill / on_order_update
                                           v
                                    +--------------+
                                    | YOUR STRATEGY|
                                    +--------------+
```

### Two clocks (why this matters to you)

qtrade replays every captured packet **twice**, on two different clocks:

- **The exchange clock** (`exchange_ts` — the timestamp MCX itself stamped on
  the packet) drives the **simulated exchange's** book. This is the book your
  orders match against.
- **The capture clock** (`recorder_ts` — when our recording server actually
  received the packet) drives the **Cache**, which is the book *you* see from
  `ctx.book()`.

The capture clock is always *behind* the exchange clock by however long the
network really took that day. So **the book you see is slightly stale, exactly
as stale as it would have been live.** You are never allowed to trade on
information you could not have had. This is not a setting you can turn off,
and you do not have to do anything to get it — it is just how replay works.

On top of that, orders take time to reach the venue. See
[§16.4](#164-order-latency-is-real).

---

## 1. Required language, toolchain, and how to build

### 1.1 Language

**Rust.** There is no Python, C++, or scripting interface. Your strategy is
compiled into the qtrade binary.

- **Edition:** 2021
- **Toolchain built and tested against:** `rustc 1.98.0`
- **Crate name:** `qtrade`

If you do not have Rust:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
rustc --version      # confirm it prints a version
```

### 1.2 How much Rust do you need?

Not much, and mostly the boring parts:

- `struct` with fields, and `impl` blocks with methods
- `&mut self` methods (all your callbacks take `&mut self`, so you can freely
  mutate your own state)
- `Option<T>` and `match` / `if let Some(x) = ...`
- `enum` for your own state machine (strongly recommended — see §11)

You do **not** need to understand lifetimes, async, threads, or unsafe code.
qtrade is single-threaded and there is no `async` anywhere in the strategy
path. Your callbacks are called one at a time, in order, and never
concurrently.

### 1.3 Building

From the repository root:

```bash
cd qtrade
cargo build --release
```

The binary lands at `qtrade/target/release/qtrade`.

Always use `--release` for real runs. A full trading day's capture file is
tens of gigabytes and hundreds of millions of messages; a debug build is
roughly an order of magnitude slower and will make a full-day backtest
take hours instead of minutes.

To run the test suite (do this after you change anything shared):

```bash
cargo test --release
```

---

## 2. Where your strategy lives

**qtrade is a library (`qtrade = "0.1"` on crates.io).** Your strategy lives in
**your own, separate Cargo crate** — you do not clone or edit the qtrade
repository to write one.

```
your-strategy-crate/
├── Cargo.toml              [dependencies] qtrade = "0.1"
└── src/
    └── main.rs              impl qtrade::Strategy for YourStruct, call qtrade::run_backtest
```

A minimal `Cargo.toml`:

```toml
[package]
name = "my-strategy"
version = "0.1.0"
edition = "2021"

[dependencies]
qtrade = "0.1"
```

There is no `.md` companion file required outside the qtrade repo itself — that
convention (one code file + one doc file per strategy folder) is this
project's own internal contributor discipline for strategies that ship *inside*
`qtrade/src/strategy/` as reference examples. Worth doing for your own crate
too if others will read your code, but qtrade does not enforce it.

Strategies shipped inside the qtrade repo itself, useful as references (read
their source, do not edit it in place — copy the pattern into your own crate):

| Folder (inside the qtrade repo) | What it is |
|---|---|
| `limit_order_book_generator/` | Pure observer. Subscribes, prints the book, **submits no orders.** Simplest possible starting point. |
| `naturalgas_bracket/` | First order-placing strategy: a time-triggered bracket trade on NATURALGAS. |
| `multi_instrument_bracket/` | Trades two instruments at once with real resting limit orders, `modify()` and `cancel()`. |
| `order_lifecycle_demo/` | A scripted walk through *every* order state qtrade can produce — the strategy compiled into the shipped `qtrade` demo binary today. Best reference for "what does this callback actually receive". |

> **One `qtrade::Strategy` type per `run_backtest` call** — `run_backtest` is
> generic over `impl Strategy`, constructed and passed in by you, so there is
> no runtime loader and no config key that selects one. But nothing stops your
> own crate from having several `[[bin]]` targets (or `examples/`), each
> constructing a different strategy — "one at a time" means per-run, not
> per-crate. See [§12](#12-running-your-strategy-the-library-entry-point).

Shared infrastructure — the `Strategy` trait, `Ctx`, `StartCtx`, and every type
`Ctx`'s own methods hand you — is exposed directly from the crate root:
`qtrade::Strategy`, `qtrade::Ctx`, `qtrade::Side`, and so on. See `qtrade/src/
lib.rs`'s own header comment in the qtrade repo for the complete list of
what's public and why it's that list and not "everything."

---

## 3. The `Strategy` trait — every callback qtrade offers

This is the complete trait. It has **twelve** methods. Only `on_start` has no
default body, so `on_start` is the only one you are *required* to write;
override the rest as you need them.

```rust
pub trait Strategy {
    // ---- required ----
    fn on_start(&mut self, ctx: &mut StartCtx);

    // ---- live and wired ----
    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, seq: u64, packet_transact_time_ns: u64) {}
    fn on_market_event(&mut self, ctx: &mut Ctx, instrument: InstrumentId, cause: BookChangeCause, seq: u64, packet_transact_time_ns: u64) {}
    fn on_book_all_message(&mut self, ctx: &mut Ctx, instrument: InstrumentId, cause: BookChangeCause, seq: u64, packet_transact_time_ns: u64) {}
    fn on_trade(&mut self, ctx: &mut Ctx, instrument: InstrumentId, trade: &Trade, seq: u64, packet_transact_time_ns: u64) {}
    fn on_fill(&mut self, ctx: &mut Ctx, fill: &FillRecord) {}
    fn on_order_update(&mut self, ctx: &mut Ctx, update: &OrderEventRecord) {}
    fn on_stop(&mut self, ctx: &mut Ctx) {}

    // ---- declared, but NOTHING CALLS THEM TODAY (see §17) ----
    fn on_warmup_complete(&mut self, ctx: &mut Ctx) {}
    fn on_timer(&mut self, ctx: &mut Ctx, timer: TimerId) {}
    fn on_session_change(&mut self, ctx: &mut Ctx, venue: Venue, phase: SessionPhase) {}
    fn on_book_state_change(&mut self, ctx: &mut Ctx, instrument: InstrumentId, state: BookState) {}
}
```

> **Important:** the last four compile, but **no code anywhere in qtrade ever
> calls them.** If you put logic in `on_timer`, it will never run. There is no
> timer facility, no warmup lifecycle, and no session-phase tracking yet. They
> are placeholders for future work. Do not build on them. See
> [§17](#17-what-does-not-exist-yet).

### 3.1 `on_start` — declare what you want to watch

```rust
fn on_start(&mut self, ctx: &mut StartCtx);
```

Called **once**, before any market data has been replayed. This is the *only*
place you can subscribe to instruments.

- You get a `StartCtx`, **not** a `Ctx`. You cannot read books (no data
  exists yet) and you cannot place orders here.
- Use it to resolve instrument names to ids and subscribe. Store the ids in
  your own struct — you will need them in every later callback.

### 3.2 `on_book` — the book for an instrument you subscribed to changed

```rust
fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, seq: u64, packet_transact_time_ns: u64);
```

| Parameter | Meaning |
|---|---|
| `ctx` | Your full context. **Orders are allowed here.** |
| `instrument` | Which instrument moved. You will get calls for every instrument you subscribed to, so always check which one this is. |
| `seq` | **Not the exchange's own sequence number**, despite what this table used to say. It is qtrade's own per-message counter (`mcx_feed_replay.rs`), incremented once for every decoded message starting from 1 — the real wire sequence number is consumed during decoding and never forwarded. Monotonic within a run; useful for ordering/logging and for joining an `on_book`/`on_market_event`/`on_book_all_message`/`on_trade` call back to the message that produced it (they share one `seq` when they come from the same underlying message), but it does not reflect gaps in the exchange's own stream. |
| `packet_transact_time_ns` | **The parameter name is misleading.** Despite the name, this is the *recorder* timestamp — when our capture server received the packet — and it is **exactly the same value `ctx.now()` returns**. It is not the exchange's `TransactTime`. The name is a leftover from before the dual-clock change; use whichever of the two you find clearer, they are identical. |

This is your main decision point. It fires **very often** — hundreds of
millions of times across a full day — so keep it cheap. Return early as fast
as you can when nothing interesting has happened.

`on_book` only ever tells you *that* your subscribed depth changed, not *why*
— to see the message itself, see `on_market_event`/`on_book_all_message`
immediately below.

### 3.2a `on_market_event` — `on_book`, told what caused it

```rust
fn on_market_event(&mut self, ctx: &mut Ctx, instrument: InstrumentId, cause: BookChangeCause, seq: u64, packet_transact_time_ns: u64);
```

Fires under **exactly the same condition as `on_book`** — your subscribed
`Depth` window at this instrument visibly changed — for the same
`(instrument, depth)` pair, at the same moment, with the same
`seq`/`packet_transact_time_ns`. The only difference is `cause`: the real
message that produced the change, instead of leaving you to infer
add/modify/cancel by diffing book snapshots yourself.

```rust
pub enum BookChangeCause {
    Add(OrderAdd),
    Modify(OrderModify),                 // carries prev_price/prev_qty AND the new price/qty
    ModifySamePriority(OrderModifySamePriority),
    Delete(OrderDelete),
    MassDelete(OrderMassDelete),
}
```

Five variants, not the full set `DecodedMessage` carries internally —
`on_market_event` never fires for a `Trade` (see `on_trade` below) or for
anything else in the raw feed (heartbeats, snapshots, instrument/product
state changes never reach this callback at all).

**Orders are allowed here**, same as `on_book`.

Never fires for a CME or DGCX instrument (§4.6): those venues are whole-book
snapshot-replace, so there is no single message to name as the cause.

### 3.2b `on_book_all_message` — every book-structural message, undeduped

```rust
fn on_book_all_message(&mut self, ctx: &mut Ctx, instrument: InstrumentId, cause: BookChangeCause, seq: u64, packet_transact_time_ns: u64);
```

Same `cause` type and scope as `on_market_event` above (never `Trade`, never
CME/DGCX) — but **not** deduped against your subscribed depth's last-seen
snapshot. It fires for *every* add/modify/delete on an instrument you
subscribed to, at *any* price level, including changes many levels deeper
than anything you actually declared interest in. Subscribing with
`Depth::Bbo` is enough to receive every message on the instrument through
this callback; the `Depth` you chose only controls `on_book`/`on_market_event`.

Fires **more often** than `on_book`/`on_market_event` — since it is not
deduped at all, two messages that net out to no visible change (an order
added then immediately cancelled at the same price/qty) both fire here, where
they might fire `on_book`/`on_market_event` zero times. Use this only if you
genuinely need every message; prefer `on_market_event` otherwise, for the
same performance reason §4.4 gives for preferring `Depth::Bbo`.

If a single strategy subscribes the same instrument at more than one `Depth`,
this still fires **exactly once per message**, not once per depth
subscription.

**Orders are allowed here**, same as `on_book`.

### 3.3 `on_trade` — a real trade printed on the tape

```rust
fn on_trade(&mut self, ctx: &mut Ctx, instrument: InstrumentId, trade: &Trade, seq: u64, packet_transact_time_ns: u64);
```

`trade` is a `&Trade` with these public fields:

```rust
pub struct Trade {
    pub seq: u32,             // sequence number of this trade message
    pub full: bool,           // true if this was a full-size (non-partial) message
    pub security_id: i64,     // native MCX token this trade is on
    pub aggressor_side: Side, // Side::Buy = a buyer lifted the offer; Side::Sell = a seller hit the bid
    pub price: Price,         // trade price, in wire units (see §7)
    pub qty: Qty,             // trade quantity, in raw units (see §7)
    pub event_time: u64,      // the exchange's TransactTime for this trade, ns
}
```

`on_trade`'s own `seq` and `packet_transact_time_ns` parameters behave exactly
as in `on_book` — the latter is the recorder timestamp, equal to `ctx.now()`,
**not** the exchange's send time. If you want the exchange's own send time for
a trade, read `trade.event_time`, which genuinely is `TransactTime`.

**Orders are allowed here.** This is where you react to tape — momentum,
aggressor imbalance, sweep detection.

Note this is somebody *else's* trade on the public feed. Your own fills come
through `on_fill`, not here.

### 3.4 `on_fill` — one of *your* orders got filled

```rust
fn on_fill(&mut self, ctx: &mut Ctx, fill: &FillRecord);
```

```rust
pub struct FillRecord {
    pub fill_id: u64,                          // sequential id, unique within this run
    pub client_order_id: ClientOrderId,        // which of YOUR orders this fill belongs to -- compare against ticket.id()
    pub strategy_id: StrategyId,
    pub instrument: InstrumentId,
    pub side: Side,                            // your side: Buy means you bought
    pub order_price: Price,                    // 2026-09-29: what the order asked to trade at (its own working_price)
    pub price: Price,                          // the real match price, wire units -- see below
    pub qty: Qty,                              // filled quantity, raw units (NOT lots)
    pub kind: FillKind,                        // Passive (you were resting) or Aggressive (you crossed)
    pub timestamp_ns: u64,
    pub queue_position_at_fill: Option<i64>,   // how much size was ahead of you when you filled; None if you were aggressive
    pub spread_improving: bool,                // true if your order improved the touch when submitted
    pub cost: Cost,                            // full tax/fee breakdown for this fill (see §15.4)
    pub markouts: Vec<(u64, Option<i64>)>,     // (horizon_ns, price move) - see §15.3
}
```

**`order_price` and `price` can legitimately differ, and often should.**
`price` is the real matched price; `order_price` is what the order itself was
submitted/resting at. For a passive fill they're always equal (a resting order
only ever fills at its own posted price). For an aggressive fill -- an `Ioc`,
marketable `LimitDay`, or `MarketToLimit` order that swept real book liquidity
-- they can differ: the order may fill at a *better* price than its own limit
if the book had better liquidity available (price improvement). Before
2026-09-29 this was a real bug, not a feature: every aggressive fill was
reported at the order's own limit regardless of what it actually matched at,
silently overstating cost/understating P&L on every such fill. If you're
diffing `order_price` against `price` yourself, `order_price == price` is the
expected case for a passive fill and *either* relation is normal for an
aggressive one.

**One `FillRecord` per real price level, not one per order.** A marketable
order that sweeps three price levels produces three `FillRecord`s, one per
level, each with that level's own real `price` -- not one record with a
single blended number. A single order can produce **several** `on_fill`
calls for this reason as well as for genuine partial fills over time; always
accumulate, never assume one fill completes an order.

> **You CANNOT submit, cancel, or modify from `on_fill`.** Calling
> `ctx.submit()` here returns `Err(CtxError::SubmitNotAllowedHere)`. See
> [§6.4](#64-the-can_submit-rule--the-single-most-important-rule-in-this-document).

### 3.5 `on_order_update` — one of *your* orders changed state

```rust
fn on_order_update(&mut self, ctx: &mut Ctx, update: &OrderEventRecord);
```

```rust
pub struct OrderEventRecord {
    pub client_order_id: ClientOrderId,  // compare against ticket.id(), or feed straight into ctx.order()
    pub strategy_id: StrategyId,         // 2026-09-25: which strategy owns this order (was implicit/hardcoded before)
    pub timestamp_ns: u64,
    pub description: String,       // human-readable reason, e.g. "denied: MAX_SINGLE_TXN_QTY"
    pub resulting_state: OrderState,
    pub order_price: Option<Price>, // the order's own working_price at this event; None only for MarketToLimit before it first rests
    pub fill_price: Option<Price>,  // 2026-09-29: Some only on a Filled/PartiallyFilled event -- the real match price. None otherwise.
}
```

`order_price` and `fill_price` used to be one field that silently switched
meaning at a fill (previously `price`, now split) -- see `FillRecord.price`'s
own note above on why a fill's real price can differ from the order's own
limit.

You get one of these for **every** state transition your order makes:
`Submitted`, `Accepted`, `Rejected`, `PartiallyFilled`, `Filled`,
`PendingUpdate`, `PendingCancel`, `Canceled`, `Denied`. See
[§9](#9-the-order-lifecycle--the-states-you-will-observe) for the full list
and what each one means.

This is where you drive your state machine: "my entry order was accepted, so
now I am waiting for a fill".

> **You CANNOT submit, cancel, or modify from `on_order_update` either.**

### 3.6 `on_stop` — the replay finished

```rust
fn on_stop(&mut self, ctx: &mut Ctx);
```

Called exactly once, right after the last record in the capture file has been
replayed. Use it for a final summary log, or to record end-of-run state.

Two things to know:

- `ctx.now()` returns **0** here — there is no "current event" once the run is
  over, so there is no meaningful timestamp to report.
- Orders are **not** allowed here (`can_submit` is false). You cannot flatten
  your book in `on_stop`. If you want to be flat at the end of the day, you
  must place the closing order from an `on_book`/`on_trade` callback before
  the data runs out.

### 3.7 Which callbacks can place orders?

| Callback | Read `ctx`? | `submit` / `cancel` / `modify`? |
|---|---|---|
| `on_start` | no (you get `StartCtx`, not `Ctx`) | no |
| `on_book` | yes | **yes** |
| `on_market_event` | yes | **yes** |
| `on_book_all_message` | yes | **yes** |
| `on_trade` | yes | **yes** |
| `on_fill` | yes | **no** — returns `Err` |
| `on_order_update` | yes | **no** — returns `Err` |
| `on_stop` | yes | no — returns `Err` |

### 3.8 Optional: settings from a params file (`declare_params` / `apply_params`)

Two optional methods let your strategy take its settings (thresholds, lot sizes, times…) from a file instead of constants in the code, so trying other values needs no rebuild. `declare_params` lists your parameters; `apply_params` receives the values before `on_start`. Leave both out and nothing changes. Full description: §13.9.

---

## 4. `StartCtx` — resolving and subscribing to instruments

`StartCtx` is handed only to `on_start`. This is the **only** place you
declare which instruments you want — `run_backtest` no longer takes a list of
names from you; whatever you `subscribe()` to here *is* the tracked
instrument set for the whole run, decided by your own code, not a parameter
the caller has to keep in sync with what your strategy actually wants.

```rust
impl StartCtx<'_> {
    pub fn instruments(&self) -> InstrumentQuery<'_>;
    pub fn resolve(&self, name: &str) -> InstrumentId;
    pub fn subscribe(&mut self, instrument: InstrumentId, depth: Depth);
}
```

### 4.1 The rule: a request either names a real instrument, or the run stops

This applies to everything in this section. There is no "quietly returns
nothing" path anywhere in instrument resolution:

> **A strategy's declared intent either resolves to a real instrument in
> today's reference data, or the run panics, loudly, right there, naming
> exactly what was asked for.** Never a silent `None`/empty result a caller
> could forget to check.

If you've used an older version of this doc: `resolve` used to return
`Option<InstrumentId>`. It doesn't any more — see §4.2.

### 4.2 `resolve(name)` — the common case: front-month future by name

```rust
let id = ctx.resolve("NATURALGAS");   // InstrumentId, not Option — panics if not real today
ctx.subscribe(id, Depth::Bbo);
```

`name` is an **underlying/commodity name**, not a contract symbol and not a
token number. `resolve` returns the `InstrumentId` for **this trading day's
front-month future** on that underlying, looked up out of that day's real MCX
contract master file (`MCXScrips.bcp`). Point qtrade at a different day's
capture file and `resolve("NATURALGAS")` automatically finds *that* day's
front-month NATURALGAS future — a different token number, resolved for you.
Your strategy code does not change.

**Panics if `name` isn't a real, tradable Future today** — a typo, an
underlying that doesn't trade that day, or a name that only exists as an
Option/Index instrument (`resolve` only ever looks for a Future — see §4.3
for anything else). This is deliberate (§4.1), not a rough edge: an
instrument your strategy depends on either exists or the run stops before
wasting time on a backtest that was quietly missing something.

`resolve` is shorthand for exactly this `ctx.instruments()` call:

```rust
ctx.instruments().underlying(name).kind_is_future().front_n_expiries(1).one()
```

### 4.3 `ctx.instruments()` — anything else: Options, a specific expiry, several kinds in one strategy

A bare name is only ever enough to specify *one* Future (underlying + "the
nearest expiry" is a complete description). It can't express an Option at
all — an Option also needs a strike and a right (call/put), and there's no
way to fit those into a `&str`. For anything beyond the common case, query
the real catalog directly:

```rust
pub struct InstrumentQuery<'a> { /* ... */ }

impl<'a> InstrumentQuery<'a> {
    pub fn venue(self, venue: Venue) -> Self;
    pub fn underlying(self, name: &str) -> Self;
    pub fn kind_is_future(self) -> Self;
    pub fn kind_is_option(self) -> Self;
    pub fn right(self, right: Right) -> Self;              // Right::Call | Right::Put
    pub fn strike(self, strike: Price) -> Self;             // exact match, wire-raw scale
    pub fn expiry(self, expiry: Date) -> Self;               // exact match
    pub fn front_n_expiries(self, n: usize) -> Self;         // nearest n, sorted
    pub fn collect(self) -> Vec<InstrumentId>;                // however many matched, zero included
    pub fn one(self) -> InstrumentId;                          // exactly one, or panic (§4.1)
}
```

Two different terminal calls, two different jobs:

- **`.one()`** — "I am naming one specific real instrument." Panics if zero
  matched (nothing today has these attributes) or more than one matched (the
  query was ambiguous — usually a missing `.right()` or `.strike()` on an
  Option query). Use this whenever you know exactly what you want.
- **`.collect()`** — open-ended enumeration. Returns whatever matched, zero
  included — use this when "how many, if any" is itself useful information
  (scanning a whole option chain, checking what's live today), not when
  you're naming a specific contract.

A worked example — a Future *and* a specific Option, in one strategy:

```rust
fn on_start(&mut self, ctx: &mut StartCtx) {
    let future = ctx.resolve("NATURALGAS");
    ctx.subscribe(future, Depth::Bbo);

    let call = ctx.instruments()
        .underlying("NATURALGAS")
        .kind_is_option()
        .right(Right::Call)
        .strike(Price::inr(250 * 100_000_000))   // Rs 250.00, wire-raw scale (§7.1)
        .front_n_expiries(1)
        .one();
    ctx.subscribe(call, Depth::Bbo);
}
```

**Looping over several strikes instead of writing each one by hand** —
`.one()` per iteration means a strike that isn't real today panics right
there, naming exactly which one, instead of silently subscribing to fewer
strikes than you asked for:

```rust
for strike_rupees in [200.0, 250.0, 300.0] {
    let strike = Price::inr((strike_rupees * 100_000_000.0) as i64);
    let id = ctx.instruments().underlying("NATURALGAS").kind_is_option()
        .right(Right::Call).strike(strike).front_n_expiries(1).one();
    ctx.subscribe(id, Depth::Bbo);
}
```

**What kinds are real today?** `FUTCOM`/`FUTIDX` (commodity and index
futures) and `OPTFUT`/`OPTIDX` (commodity and index options) all load —
`Right`, `Exercise` (`Call`/`Put`, `European`/`American`), `PricingModel`
(MCX's real "Options Pricing Model" column — `Black76` on every real option
checked so far), and `Settlement` (`Cash`/`Physical`, derived from the real
per-instrument Delivery Mode column, not assumed) are all real attributes on
`InstrumentKind::Option`/`Future` — see §5.3.

### 4.4 `subscribe(instrument, depth)` — start receiving that instrument's data

```rust
ctx.subscribe(id, Depth::Bbo);
```

`Depth` is:

```rust
pub enum Depth {
    Bbo,        // best bid and best offer only
    Top(u8),    // the best N price levels on each side
}
```

- `Depth::Bbo` — you will be woken on changes to the touch. Cheapest.
- `Depth::Top(5)` — you will be woken on changes within the top 5 levels.

**If you do not subscribe to an instrument, you will never get `on_book`,
`on_market_event`, `on_book_all_message`, or `on_trade` for it.** The `Depth`
you request controls when `on_book`/`on_market_event` *wake*; `ctx.book()`
always gives you the full rebuilt book regardless.

How the wake-up filter actually works: on every book touch, the dispatcher
compares your subscribed slice of the book against the previous one and calls
`on_book`/`on_market_event` **only if that slice changed value**. With
`Depth::Bbo` it compares `best_bid()`/`best_ask()`; with `Depth::Top(n)` it
compares `book.depth(n)`. `on_book_all_message` ignores this comparison
entirely — see §3.2b — so subscribing at any `Depth` is enough to receive
every message on that instrument through it.

> **Prefer `Depth::Bbo` unless you genuinely need depth.** The `Top(n)`
> comparison calls `book.depth(n)`, which **allocates a `Vec` on every book
> touch for that instrument** — hundreds of millions of times across a full
> day. `Bbo` compares two `Option<PriceLevel>`s and allocates nothing.

You may subscribe to several instruments, and you will be woken for each of
them. **Always check the `instrument` parameter** at the top of `on_book` /
`on_trade` — you will otherwise act on the wrong contract.

### 4.5 A complete `on_start`, several underlyings

```rust
const UNDERLYINGS: &[&str] = &["NATURALGAS", "CRUDEOIL"];

fn on_start(&mut self, ctx: &mut StartCtx) {
    for name in UNDERLYINGS {
        // Panics loudly if `name` isn't a real front-month future today
        // (§4.1) -- no else-branch needed, there is nothing to check.
        let id = ctx.resolve(name);
        ctx.subscribe(id, Depth::Bbo);
        self.instruments.push((*name, id));
        tracing::info!("{}", logging::line(
            "MyStrategy", None, "SUBSCRIBE",
            &format!("{name} -> token {}", id.0)));
    }
}
```

`UNDERLYINGS` here is just a `const` on your own strategy module — a
convenient way to keep a strategy and its own instrument list in one place,
the same convention every strategy in this tree follows. It's not read by
`run_backtest` or anything else automatically; your `on_start` is what turns
it into real subscriptions, exactly as shown above.

### 4.6 Three venues: MCX, CME and DGCX in one strategy

qtrade has **one traded venue and two read-only ones**:

| Venue | `Venue::` | Traded? | Book | `underlying(..)` value | Currency |
|---|---|---|---|---|---|
| MCX | `MCX` | **yes** | full order book (every order visible) | the product symbol, e.g. `"CRUDEOIL"`, `"NATURALGAS"` | `INR` |
| CME | `CME` | no, pricing signal only | 5-level price ladder, replaced wholesale on each update | `"CRUDEOIL"`, `"NATURALGAS"` (deliberately the same names as MCX) | `USD` |
| DGCX | `DGCX` | no, pricing signal only | top of book only (level 0) | `"DINR"` (the exchange's own product symbol) | `USD` |

The filter and subscribe steps are identical on every venue — only the
`.venue(..)` and `.underlying(..)` values change:

```rust
fn on_start(&mut self, ctx: &mut StartCtx) {
    let mcx  = ctx.instruments().venue(Venue::MCX ).underlying("CRUDEOIL").kind_is_future().front_n_expiries(1).one();
    let cme  = ctx.instruments().venue(Venue::CME ).underlying("CRUDEOIL").kind_is_future().front_n_expiries(1).one();
    let dinr = ctx.instruments().venue(Venue::DGCX).underlying("DINR"    ).kind_is_future().front_n_expiries(1).one();
    ctx.subscribe(mcx,  Depth::Bbo);
    ctx.subscribe(cme,  Depth::Bbo);
    ctx.subscribe(dinr, Depth::Bbo);
}
```

Things to know before you rely on it:

- **`ctx.resolve(name)` is MCX-only.** It is shorthand for
  `.venue(Venue::MCX)...`, so it never returns a CME or DGCX instrument. For
  those, use `ctx.instruments()` with the venue as above.
- **`underlying` is a product symbol, not the thing underneath it.** On MCX
  it is the symbol column of the contract file (`CRUDEOIL`, `CRUDEOILM`), and
  what you trade is the future. DGCX follows the same rule: `"DINR"`, not
  `"INR"` (which would look like a currency) and not `"Indian Rupee"`.
- **Read-only means read-only.** You can subscribe, read `ctx.book(id)`, and
  get `on_book` for a CME or DGCX instrument, but **any order on one is
  denied locally** with `DenyReason::ReadOnlyVenue`. Nothing reaches a venue.
- **Contract months are chosen per venue.** `front_n_expiries(1)` gives each
  venue's *own* nearest expiry, and they need not be the same month: on
  15_09_2026 MCX CRUDEOIL was the 2026-09 contract while CME CRUDEOIL's
  nearest was 2026-10. If you pair them, choose deliberately (`.expiry(..)`).
- **DGCX carries one instrument, DINR**, and its own feed holds one expiry
  (the nearest). It publishes top of book only, so `Depth::Top(n)` shows one
  level on that side.
- **Each venue needs its data path in the config** (§13.4): `cme_recorded_feed_directory`
  for CME, `dgcx_recorded_feed_directory` for DGCX. Subscribing to one without its key
  set stops the run at startup, naming the missing key.
- **DGCX's contract file must be current.** If you subscribe to a DGCX instrument and the day's `DGCX_Contract` lists
  an expiry that had already passed on the recording date, the run **stops
  loudly** (this happens with the file as recorded today, whose expiry is
  stale; runs that do not use DGCX are unaffected). Point `dgcx_contract_path` at a corrected copy; see
  `qtrade/src/dgcx_refdata/dgcx_refdata_user_doc.md`. This is separate from
  the price scale problem below and is a data fix, not a strategy one.
- **Prices are on different scales per venue** (§7.5). Never compare a raw
  MCX price with a raw CME or DGCX one.

---

## 5. `Ctx` — everything you can read

`Ctx` is handed to every callback except `on_start`. Reads work from *any*
callback. This section covers all seven read methods; §6 covers the three
write methods.

### 5.1 `ctx.book(instrument) -> Option<&dyn Book>`

The rebuilt order book for that instrument, as *you* are allowed to see it
(on the capture clock — see §0).

Returns `None` if you never subscribed to that instrument, or if no data for
it has arrived yet.

The `Book` trait gives you five methods:

```rust
pub trait Book {
    fn best_bid(&self) -> Option<PriceLevel>;
    fn best_ask(&self) -> Option<PriceLevel>;
    fn depth(&self, n: usize) -> Vec<PriceLevel>;
    fn qty_at_price(&self, side: Side, price: Price) -> Qty;
    fn state(&self) -> BookState;
}

pub struct PriceLevel {
    pub price: Price,     // wire units - see §7
    pub qty: Qty,         // raw units - see §7
    pub order_count: u32, // how many separate orders make up this level
}
```

- **`best_bid()` / `best_ask()`** — the touch. `None` when that side is empty.
  This is what you will use 95% of the time.
- **`depth(n)`** — the best `n` **bid** levels, best-to-worst, **followed by**
  the best `n` **ask** levels, best-to-worst, in one flat `Vec`. There is no
  marker between the two halves, and if either side has fewer than `n` levels
  the vector is shorter and you cannot tell where the split is. **Use
  `best_bid()`/`best_ask()`/`qty_at_price()` when you need certainty**; use
  `depth(n)` only for display or for coarse shape metrics.
- **`qty_at_price(side, price)`** — total resting quantity at exactly that
  price on that side. `Qty::from_raw(0)` if nothing is there.
- **`state()`** — see below.

### 5.2 `BookState` — is this book trustworthy?

```rust
pub enum BookState {
    Uninit,      // no data has arrived for this instrument yet
    Recovering,  // a gap was detected; the book is being rebuilt and is NOT reliable
    Ok,          // healthy
    Stale,       // no update for an unusually long time
}
```

**Check this before trading.** A defensive strategy starts every decision with:

```rust
let Some(book) = ctx.book(instrument) else { return };
if book.state() != BookState::Ok { return; }
let (Some(bid), Some(ask)) = (book.best_bid(), book.best_ask()) else { return };
```

### 5.3 `ctx.refdata() -> &InstrumentMaster`

The day's reference data — the parsed MCX contract master file. This is where
you get an instrument's *rules*.

```rust
let inst = ctx.refdata().get(instrument);   // Option<&Instrument>
```

```rust
pub struct Instrument {
    pub id: InstrumentId,
    pub venue: Venue,
    pub native_id: i64,             // the exchange's own token number
    pub kind: InstrumentKind,       // Future { .. } / Option { .. } -- see below
    pub tick_size: Price,           // minimum price increment, wire units
    pub lot_size: LotSize,           // units of the commodity per lot (2026-09-29: was a bare i64)
    pub multiplier: i64,
    pub max_single_order_qty: i64,  // MAX ORDER SIZE IN LOTS - see below
    pub price_band: Option<...>,    // that day's lower/upper circuit
    pub currency: Currency,         // INR (MCX) or USD (CME, DGCX) -- see §7.5
}
```

`kind` is where an instrument's *type-specific* attributes live — an enum,
not one flat struct with optional fields, so it's impossible to accidentally
build (say) a Future with a strike price:

```rust
pub enum InstrumentKind {
    Future { underlying: String, expiry: Date, contract_month: YearMonth, settlement: Settlement },
    Option { underlying: String, expiry: Date, strike: Price, right: Right, exercise: Exercise, settlement: Settlement, pricing_model: PricingModel },
    Equity { series: String },   // not real today -- no BCP row models this
    Spread { leg1: InstrumentId, leg2: InstrumentId },   // not real today -- no BCP row models this
}
```

You don't construct these yourself — you only ever read them back via
`ctx.refdata().get(id).kind` for an instrument you already resolved through
§4. `settlement` (`Cash`/`Physical`) and, for Options, `pricing_model`
(`BlackScholes`/`Black76`/`Bachelier`) are both real, derived from MCX's own
reference columns, not assumed defaults.

The two fields you will actually use constantly:

**`tick_size`** — every limit price you submit **must** be an exact multiple of
this, or the order is denied locally with `DenyReason::TickSize`. Always round
to it:

```rust
fn tick_raw(ctx: &Ctx, instrument: InstrumentId) -> i64 {
    ctx.refdata().get(instrument).map(|i| i.tick_size.raw()).filter(|t| *t > 0).unwrap_or(10_000_000)
}

// round a raw price DOWN to the tick grid
let px = Price::inr((raw / tick) * tick);
```

**`max_single_order_qty`** — the maximum number of **lots** a single order may
carry. This is a real, per-instrument, per-day value parsed straight out of
MCX's contract file (MCX calls it the *Maximum single transaction quantity*;
you may hear it called "freeze quantity"). It is a start-of-day constant — it
does not change during the session. For NATURALGAS on a recent day it was
**48 lots**, not some large round number. If you submit more than this, the
order is denied locally with `DenyReason::MaxSingleOrderQty` and it never
reaches the venue.

```rust
fn max_order_lots(ctx: &Ctx, instrument: InstrumentId) -> i64 {
    ctx.refdata().get(instrument).map(|i| i.max_single_order_qty).filter(|q| *q > 0).unwrap_or(1)
}
```

If you want a bigger position than one order allows, you must slice it into
several orders yourself. qtrade will not do it for you.

### 5.4 `ctx.now() -> u64`

The current simulation time in **nanoseconds since the Unix epoch**, on *your*
clock (the capture clock). This is the timestamp of the event currently being
delivered to you.

This is what you use for all time-based logic — "has 30 seconds passed since I
entered?", "is it past 14:30 IST?".

```rust
const ENTRY_NS: u64 = 1_787_286_600_000_000_000;  // 10:00 IST on 21-08-2026
if ctx.now() < ENTRY_NS { return; }
```

What it actually is, per callback:

| Callback | `ctx.now()` returns |
|---|---|
| `on_book` / `on_trade` | The recorder timestamp of the packet being delivered — the same value as the `packet_transact_time_ns` parameter. |
| `on_fill` | `fill.timestamp_ns` |
| `on_order_update` | `update.timestamp_ns` |
| `on_stop` | **`0`** — there is no current event once the run is over. |

To turn a nanosecond timestamp into a readable IST string for a log message,
use `logging::fmt_ist(now_ns)`.

### 5.5 `ctx.order(client_order_id: ClientOrderId) -> Option<&Order>`

Look up one of your own orders by its id.

**2026-09-25 (`dev_order_ticket`): ids are now real types, not bare integers.**
`submit()` returns an `OrderTicket` (see §6.1), not a `u64` — but `order()`
specifically takes the narrower `ClientOrderId`, via `ticket.id()`, not the
ticket itself:

```rust
let ticket = ctx.submit(instrument, Side::Buy, OrderType::LimitDay(px), Lots(1))?;
let order = ctx.order(ticket.id());   // Option<&Order>
```

The reason `order()` doesn't just take an `OrderTicket` like `cancel`/`modify`
do: `on_fill`/`on_order_update` hand you a `FillRecord`/`OrderEventRecord`
carrying a bare `client_order_id: ClientOrderId` (not a ticket, see §5.2/§6.4)
— requiring a ticket would force you to look up your own stored one just to
read an order you were *just told about*. `order()` is a read (a wrong id
returns `None`); `cancel`/`modify` *act* (a wrong ticket would act on the
wrong order), which is why those two need the fuller identity.

```rust
pub struct Order {
    pub client_order_id: ClientOrderId,
    pub venue_order_id: Option<VenueOrderId>,  // the exchange's own id; None until the venue accepts it
    pub strategy_id: StrategyId,
    pub instrument: InstrumentId,
    pub side: Side,
    pub order_type: OrderType,
    pub requested_qty: Qty,              // raw units
    pub state: OrderState,               // see §9
    pub filled_qty: Qty,                 // raw units
    pub leaves_qty: Qty,                 // raw units still working
    pub working_price: Option<Price>,    // where it is resting now, if it is resting
    pub deny_reason: Option<DenyReason>,
    pub reject_reason: Option<RejectReason>,
    pub cancel_reason: Option<CancelReason>,
    pub spread_improving: bool,
    pub submitted_at_ns: u64,            // 2026-09-25: when you called submit() — no more hand-rolling this yourself
}
```

Returns `None` if that id was never issued by this run.

This is the honest way to answer "is my order still working?":

```rust
let still_working = ctx.order(ticket.id())
    .map(|o| o.leaves_qty.0 > 0)
    .unwrap_or(false);
```

> **You do not need `venue_order_id` for anything.** qtrade handles the
> translation to the exchange's own order id internally. `cancel`/`modify`
> take the `OrderTicket` `submit` gave you directly; `order` takes its
> `.id()`. `venue_order_id` is exposed for logging and diagnostics only.

### 5.6 `ctx.position(instrument) -> i64`

Your strategy's **net position in that instrument, in lots**. Positive is
long, negative is short, `0` if you have never traded it.

This is *your* position, not the firm's. If two strategies were running (not
possible today — one strategy at a time), each would see only its own.

### 5.7 `ctx.pnl() -> Pnl`

```rust
pub struct Pnl {
    pub gross: f64,   // rupees, before costs
    pub net: f64,     // rupees, after all taxes/fees/brokerage
}
```

Again, *your* strategy's P&L, not the firm's.

`gross` is mark-to-market plus realised. `net` is `gross` minus every cost
charged so far. The difference between them is real and often large — see
§15.4.

### 5.8 `ctx.cost(instrument, qty, price, side) -> Option<Cost>`

**Pre-trade cost query.** Asks: "if I filled `qty` lots of `instrument` at
`price` on `side`, what would that cost me?"

```rust
let c = ctx.cost(instrument, Lots(5), px, Side::Buy);
if let Some(c) = c {
    if c.total_rupees > my_expected_edge { return; }   // not worth it
}
```

Returns `None` only if the instrument is not in the engine's registry at all.

This runs the **exact same cost model** that a real fill is later charged
through, so your pre-trade estimate and your realised accounting can never
quietly disagree.

See §15.4 for the full `Cost` breakdown.

### 5.9 `ctx.venue_book_for_debug(instrument) -> Option<&dyn Book>` — troubleshooting only, never strategy logic

**Not for `on_book`/`on_trade`/normal use.** Every other `ctx.*` read comes
from `Cache` — the same honest, `recorder_ts`-delayed view a live strategy
would actually have. `venue_book_for_debug` is the opposite: it reads
`SimExchange`'s own real book, the venue's true state, which **no live
strategy could ever see directly**. It exists for exactly one situation —
a fill (or a missing fill) looks wrong, and you need to see what the venue
actually had at that instant to find out why — added directly after an
engineer's colleague's strategy wasn't filling and there was no way to
compare the two sides.

It only works in `[run] mode = "research"` (§13.2) — call it from a
`"backtest"` (or, eventually, `"live"`) run and it panics immediately, every
time, with no data returned first. This is not a lint or a warning you can
ignore: it is a hard, unconditional gate, checked before anything else in the
method runs. There is no way to make it succeed outside that mode.

Even inside `research` mode, every single call prints a loud
warning to stdout and to `events.log`, and is counted — if the count is ever
nonzero when the run ends, `report.txt` prints an impossible-to-miss banner
naming exactly how many times it was called. **If you ever see that banner
on a real run, something is wrong**: either a debug call was left in by
accident, or — far more seriously — its result fed a real
`ctx.submit`/`cancel`/`modify` decision, which means every result in that
run is a look-ahead-biased fabrication, not a real backtest.

The right way to use it: inside `on_fill`/`on_order_update`, print or log
`ctx.venue_book_for_debug(instrument)` alongside `ctx.book(instrument)`, eyeball
the difference, and remove the call once you understand what happened. Better
still — pair it with the LOB viewer (§13.8), which records both books over
the whole run and lets you scrub through time, so you don't have to guess
which instant to print.

---

## 6. `Ctx` — everything you can do (submit / cancel / modify)

Three methods. All three return `Result<_, CtxError>` and all three fail with
the same error if called from a callback that does not allow orders.

```rust
pub enum CtxError {
    SubmitNotAllowedHere,
}
```

### 6.1 `ctx.submit(instrument, side, order_type, qty) -> Result<OrderTicket, CtxError>`

**2026-09-25 (`dev_order_ticket`): returns a real `OrderTicket`, not a bare
`u64`.** qtrade used to hand back your raw `client_order_id`; now it hands
back a small, `Copy` value identifying *both* the order and the strategy
that owns it:

```rust
pub struct OrderTicket { /* strategy: StrategyId, id: ClientOrderId — private fields, accessors only */ }
impl OrderTicket {
    pub fn id(self) -> ClientOrderId;
    pub fn strategy(self) -> StrategyId;
}
```

```rust
let ticket = ctx.submit(
    instrument,            // InstrumentId
    Side::Buy,             // Side::Buy or Side::Sell
    OrderType::LimitDay(px),  // see §8
    Lots(1),               // QUANTITY IN LOTS
)?;
```

Keep `ticket` — it's what `cancel`/`modify` take directly. A `FillRecord`/
`OrderEventRecord` you receive later carries the bare `client_order_id:
ClientOrderId` instead (not a ticket — see §5.2/§6.4); compare it against
`ticket.id()`, or use it straight in `ctx.order(...)`, to know which of your
tracked orders it's about.

**Why a ticket and not just a real id type:** the old `u64` couldn't tell an
order id from a timestamp or an instrument token — everything compiled, none
of it was checked. `ClientOrderId`/`VenueOrderId`/`StrategyId` are now real,
distinct types (private inner field — nothing outside qtrade can construct
one, so `ctx.cancel(some_number_you_made_up)` doesn't compile), and
`OrderTicket` bundles the two pieces (`strategy`, `id`) that are known the
instant `submit` returns and never change afterward. Everything that *does*
change — `state`, `filled_qty`, `working_price` — deliberately isn't on the
ticket, so holding one can never go stale; read those fresh via `ctx.order()`.

**Important:** `Ok(ticket)` does **not** mean the order was accepted. It means
qtrade issued you an id. The order may already have been denied by a local
gate, and you will find out via `on_order_update` with `state == Denied`.
`submit` returns `Err` **only** when you called it from a forbidden callback.

The quantity parameter is `Lots` — a lot count, e.g. `Lots(5)` for 5 lots.
This is the one place in the strategy API that takes lots rather than raw
units. See §7.

### 6.2 `ctx.cancel(ticket: OrderTicket) -> Result<(), CtxError>`

```rust
ctx.cancel(ticket)?;
```

Requests cancellation of one of your working orders. It only acts on an order
whose state is open (`state.is_open()`: `Accepted`, `PartiallyFilled`,
`PendingUpdate`, `PendingCancel` — §9). In any other state (`Submitted`,
`Denied`, `Rejected`, `Filled`, `Canceled`, `Expired`) nothing is sent,
**no `on_order_update` arrives**, and the call still returns **`Ok(())`**.

`Ok(())` therefore does not mean "cancelled", or even "cancel sent". qtrade
does not stop you calling `cancel` at the wrong moment, and it does not tell
you when the call was a no-op; knowing the order's state before you call it is
your strategy's job — see §9.4.

The most common case: cancelling an order that is still `Submitted` (on its way
to the venue, inside the order round-trip latency, §16.4). A real MCX cancel
needs the exchange's own `OrderID`, i.e. `venue_order_id`, which does not exist
until the venue has accepted the order. Wait for `Accepted` in
`on_order_update`, then cancel from the next market-data callback (`on_book`,
`on_market_event`, `on_book_all_message` or `on_trade`).

When it does act, you will see the outcome as `on_order_update` with
`PendingCancel`, then `Canceled` — or `Filled`, if a fill reached the order
before the cancel did (the cancel arrives to find nothing resting).

### 6.3 `ctx.modify(ticket: OrderTicket, new_qty, new_price) -> Result<(), CtxError>`

```rust
// change price and quantity
ctx.modify(ticket, Qty::from_raw(1 * RAW_QTY_PER_LOT), Some(new_px))?;

// change quantity only, leave the price where it is
ctx.modify(ticket, Qty::from_raw(2 * RAW_QTY_PER_LOT), None)?;
```

> **⚠ Watch the units.** `submit` takes `Lots`. `modify` takes **`Qty`**, which
> is in **raw units**, where `1 lot == 10_000 raw units`
> (`types::RAW_QTY_PER_LOT`). Passing `Qty::from_raw(1)` when you meant one lot will
> silently ask for 1/10000th of a lot. This is the most common mistake new
> strategy authors make in this codebase.

**Queue-priority rules, which are real and matter:**

- **Reducing quantity at the same price keeps your place in the queue.** This
  is how you shrink a quote without losing your spot.
- **Increasing quantity loses priority**, even at the same price — you go to
  the back.
- **Changing the price loses priority** — you are a new order at the new price.

**`modify` only acts on an order that is `Accepted` or `PartiallyFilled`** —
narrower than `cancel`. On `Submitted`, `PendingUpdate` (an earlier modify
still in flight), `PendingCancel`, or any terminal state it does nothing, sends
nothing, produces no `on_order_update`, and still returns `Ok(())`. Same rule as
§6.2: track the state yourself (§9.4) and only modify when it will do
something.

When it does act, you will see `on_order_update` with `PendingUpdate`, then
`Accepted`.

### 6.4 The `can_submit` rule — the single most important rule in this document

**You may only place, cancel, or modify orders from `on_book` and
`on_trade`.**

From `on_fill`, `on_order_update`, or `on_stop`, all three methods return
`Err(CtxError::SubmitNotAllowedHere)` and do nothing.

This is deliberate, not a limitation to work around. `on_fill` and
`on_order_update` are *notification* callbacks — they tell you what already
happened. Letting a strategy chain new orders directly off a fill notification
produces re-entrancy that is impossible to reason about, and does not match how
a real trading system's control path works.

**The correct pattern** is to set a flag in your state machine from the
notification callback, and act on it from the next `on_book`:

```rust
enum State { Idle, WaitingForEntryFill, ReadyToExit, Done }

fn on_fill(&mut self, _ctx: &mut Ctx, fill: &FillRecord) {
    // NOTE: no orders here. Just record and advance the state machine.
    // `fill.client_order_id` is a bare ClientOrderId -- compare against
    // the stored ticket's `.id()` (self.entry_id: Option<OrderTicket>).
    if self.state == State::WaitingForEntryFill && self.entry_id.map(|t| t.id()) == Some(fill.client_order_id) {
        self.entry_price = Some(fill.price);
        self.state = State::ReadyToExit;
    }
}

fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, _seq: u64, _t: u64) {
    if self.state == State::ReadyToExit {
        // ...and NOW we can act on it.
        let ticket = ctx.submit(instrument, Side::Sell, OrderType::LimitDay(px), Lots(1)).unwrap();
        self.exit_id = Some(ticket);
        self.state = State::Done;
    }
}
```

Because `on_book` fires constantly, the delay between setting the flag and
acting on it is negligible — typically the very next market message.

---

## 7. Types and units — read this before you write a number

qtrade uses newtype wrappers over `i64` so you cannot accidentally pass a
price where a quantity belongs. All of them live in `qtrade::types`.

**`Price` and `Qty` are value objects, not bare wrapped integers
(2026-09-29).** There is no `Price(n)`/`Qty(n)` tuple constructor — you
build one through a named smart constructor instead, and read the raw
number back through a method, not a public field:

```rust
pub struct Price { /* private */ }   // a price, in wire units, composed with a Currency
pub struct Qty { /* private */ }     // a quantity, in raw units
pub struct Lots(pub i64);            // a quantity, in LOTS
pub struct LotSize(pub i64);         // an instrument's own lot definition (Instrument.lot_size) -- not a quantity you trade
pub struct InstrumentId(pub u32);    // MCX: the native token; CME ids start at 100_000_000, DGCX at 200_000_000, NSE FO = 300_000_000 + token, NSE CM = 400_000_000 + token
pub enum Side { Buy, Sell }
```

```rust
let px = Price::inr(bid.price.raw() - 3 * tick);   // build: Price::inr / Price::usd
let raw = px.raw();                                // read: .raw(), not .0
let q = Qty::from_raw(3 * qtrade::RAW_QTY_PER_LOT);
```

You'll almost always use `Price::inr` — every MCX (and future NSE) price is
INR. `Price::usd` exists for CME/DGCX, which are read-only today, so you're
unlikely to construct one yourself. **`Price::inr(x) + Price::usd(y)`
panics** — a `Price`'s currency travels with it through `+`/`-`, on
purpose: MCX and a USD-quoted venue's raw numbers are never legitimately
comparable without an explicit conversion, and this makes that a loud
error instead of a silent wrong number.

### 7.1 The two scale constants — memorise these

```rust
pub const WIRE_PRICE_PER_RUPEE: i64 = 100_000_000;   // 1e8
pub const RAW_QTY_PER_LOT:      i64 = 10_000;        // 1e4
```

| Concept | Type | Unit | Conversion |
|---|---|---|---|
| Price | `Price` (build: `::inr`/`::usd`, read: `.raw()`) | wire units | `rupees = raw / 100_000_000` |
| Quantity (books, fills, `modify`) | `Qty` (build: `::from_raw`, read: `.raw()`) | raw units | `lots = raw / 10_000` |
| Quantity (`submit` only) | `Lots(i64)` | lots | — |

### 7.2 Worked conversions

```rust
const RUPEE_RAW: f64 = 100_000_000.0;

// wire price -> rupees, for printing
let rupees = bid.price.raw() as f64 / RUPEE_RAW;         // 26_330_000_000 -> 263.30

// rupees -> wire price (avoid; prefer building from an existing book price)
let px = Price::inr((263.30 * RUPEE_RAW) as i64);

// raw qty -> lots
let lots = level.qty.raw() / qtrade::RAW_QTY_PER_LOT;   // 420_000 -> 42

// lots -> raw qty, for modify()
let q = Qty::from_raw(3 * qtrade::RAW_QTY_PER_LOT);           // 3 lots -> Qty::from_raw(30_000)
```

### 7.3 Prices must sit on the tick grid

A limit price that is not an exact multiple of the instrument's `tick_size` is
denied locally, before it ever reaches the venue. Never compute a price by
multiplying a float; always derive it from the book and step by ticks:

```rust
let tick = ctx.refdata().get(instrument).map(|i| i.tick_size.raw()).unwrap_or(0);
if tick <= 0 { return; }

// three ticks below the bid - guaranteed on-grid because `bid.price` already is
let px = Price::inr(bid.price.raw() - 3 * tick);
```

If you must round an arbitrary raw number onto the grid:

```rust
let down = Price::inr((raw / tick) * tick);                      // round down
let up   = Price::inr(((raw + tick - 1) / tick) * tick);         // round up
```

### 7.4 Other types you will meet

```rust
pub enum Venue { MCX, CME, DGCX }
pub struct Date(pub i64);
pub struct YearMonth { pub year: i32, pub month: u32 }
```

### 7.5 Price scale and currency differ by venue

The constants in §7.1 (`1e8` wire units per rupee) are **MCX's**. CME and DGCX
publish prices in US dollars, on their own smaller scale, and
`Instrument.currency` says which you have (`Currency::INR` for MCX,
`Currency::USD` for CME and DGCX):

| Venue | Currency | Raw price → real price | Example raw → real |
|---|---|---|---|
| MCX | `INR` | `raw / 100_000_000` rupees | `958_300_000_000` → Rs 9,583.00 |
| CME | `USD` | `raw / 100` dollars | `10_300` → $103.00 |
| DGCX (DINR) | `USD` | `raw / 100` US **cents per 100 INR** | `10_419` → 104.19 cents per 100 INR |

- **`tick_size` is on the same scale as that venue's prices.** MCX CRUDEOIL is
  `100_000_000` (Rs 1.00); CME and DGCX are `1` (one raw unit: $0.01 on CME
  crude, one tick of US$0.01 on DINR).
- **There is no built-in cross-venue conversion.** Convert each venue's price
  yourself before comparing or combining. The engine's cost and P&L code
  assumes MCX's rupee scale, which is safe today only because CME and DGCX are
  read-only and never trade.
- **DINR arithmetic:** one contract is INR 2,000,000, quoted per 100 INR, so a
  contract is worth `200 x price` dollars at a quote in cents, and one tick
  moves it by exactly US$2.00.

---

## 8. Order types qtrade supports

qtrade supports **four** order types. They are the ones an MCX CTCL member can
actually send; there is no "market order" that rests forever, no stop order, no
iceberg.

```rust
pub enum OrderType {
    LimitDay(Price),       // a normal resting limit order
    BookOrCancel(Price),   // post-only
    Ioc(Price),            // immediate-or-cancel
    MarketToLimit,         // sweep, then rest the remainder
}
```

### 8.1 `LimitDay(price)` — the workhorse

MCX `OrdType=2`, `TimeInForce=0` (Day).

A normal limit order. If it crosses the book on arrival, it fills immediately
against whatever is available; the unfilled remainder **rests** at your limit
price for the rest of the day.

```rust
ctx.submit(inst, Side::Buy, OrderType::LimitDay(Price::inr(bid.price.raw() - 3 * tick)), Lots(1))?;
```

Use this for: passive quoting, resting entries, resting exits, and for
aggressive fills where you also want to leave the remainder working.

### 8.2 `BookOrCancel(price)` — post-only

You are telling the exchange: *I only want to make, never take.* If the order
would cross the opposite side on arrival, the venue **rejects it outright** —
`RejectReason::WouldCross` — and nothing is placed. Otherwise it rests.

```rust
// safe passive quote: guaranteed to never pay the spread
ctx.submit(inst, Side::Buy, OrderType::BookOrCancel(Price::inr(bid.price.raw())), Lots(1))?;
```

Use this when accidentally crossing would be worse than not trading at all.

### 8.3 `Ioc(price)` — immediate-or-cancel

MCX `TimeInForce=3`. Fills whatever is available at or better than your limit,
right now, and **cancels the rest instantly**. Nothing ever rests.

You will see a `Filled`/`PartiallyFilled` update, then a `Canceled` update with
`CancelReason::IocRemainder`.

Use this to take liquidity without leaving a footprint behind.

### 8.4 `MarketToLimit` — sweep, then rest

MCX `OrdType=5`. Takes no price from you. It sweeps the opposite side
aggressively, and any remainder is left **resting at the price of the last
trade it made**.

If there is no liquidity at all on the other side, it is rejected with
`RejectReason::NoLiquidityForResidual`.

Use this for urgent fills where you still want the remainder working at a sane
price.

### 8.5 Choosing

| You want to... | Use |
|---|---|
| quote passively and stay in the queue | `LimitDay` or `BookOrCancel` |
| guarantee you never cross | `BookOrCancel` |
| take liquidity now, leave nothing behind | `Ioc` |
| take liquidity now, leave the rest working | `LimitDay` at an aggressive price, or `MarketToLimit` |
| get out urgently | `MarketToLimit` or an aggressive `LimitDay` |

---

## 9. The order lifecycle — the states you will observe

Every order you submit walks through a subset of these eleven states. You are
told about every transition via `on_order_update`.

```rust
pub enum OrderState {
    Initialized,      // created internally; you will not normally observe this
    Denied,           // OUR OWN gate refused it. It never left the building.
    Submitted,        // passed our gates, on its way to the venue
    Accepted,         // the venue accepted it and it is resting in the book
    Rejected,         // the VENUE refused it
    PartiallyFilled,  // some quantity filled; the remainder is still working
    Filled,           // fully filled. Terminal.
    PendingUpdate,    // you called modify(); waiting for the venue
    PendingCancel,    // you called cancel(); waiting for the venue
    Canceled,         // terminal
    Expired,          // terminal (no expiry mechanism is wired up today)
}
```

`OrderState` (exported as `qtrade::OrderState`) has three helpers. Use them
instead of writing your own `matches!` lists:

| Helper | `true` for | Question it answers |
|---|---|---|
| `state.is_terminal()` | `Denied`, `Rejected`, `Filled`, `Canceled`, `Expired` | Is this order finished? Nothing further can happen to it. |
| `state.is_open()` | `Accepted`, `PartiallyFilled`, `PendingUpdate`, `PendingCancel` | Do I have a quote in the market? (`PendingCancel` counts: until the venue confirms, you are still exposed.) |
| `state.is_inflight()` | `Submitted`, `PendingUpdate`, `PendingCancel` | Is a message out, awaiting the venue's reply? |

**`Submitted` is neither open nor terminal.** An order you have just submitted
is not in the book yet, and it is not finished either. A strategy that checks
`!is_open()` to mean "I have no order, submit another one" will submit a
duplicate during every order round trip. The test for "is this order still
mine to worry about?" is `!state.is_terminal()`.

### 9.1 Denied vs Rejected — an important distinction

- **`Denied`** — *we* stopped it. It never reached the exchange. This is a
  local pre-trade risk gate catching a bad order. Your fault, and cheap.
- **`Rejected`** — the *venue* stopped it. It went out, and came back refused.

**`DenyReason` — why *we* refused it:**

| Reason | Meaning | How to avoid |
|---|---|---|
| `TickSize` | Your limit price is not a multiple of `tick_size` | §7.3 |
| `MaxSingleOrderQty` | More lots than `instrument.max_single_order_qty` allows | §5.3 — slice it |
| `RmsRejected` | The risk-management layer said no | check your position limits |
| `LocalOtrOrRate` | You exceeded the local order-to-trade ratio / message rate | slow down |
| `UnknownInstrument` | That `InstrumentId` is not registered for order entry | you subscribed to something not in `UNDERLYINGS` |
| `ReadOnlyVenue` | The instrument is on CME or DGCX, which are market-data only | trade MCX instruments only; use CME/DGCX as signals (§4.6, §16.18) |
| `OutsideSessionWindow` | `ctx.now()` is before `[run].session_start` or after `session_end` | expected outside the window you configured (§13.4); if you see it inside, check the window |

**`RejectReason` — why the *venue* refused it:**

| Reason | Meaning |
|---|---|
| `WouldCross` | A `BookOrCancel` order that would have taken liquidity |
| `NoLiquidityForResidual` | A `MarketToLimit` order with nothing to sweep |
| `UnknownInstrument` | The venue does not know that instrument |
| `OtrOrRateExceeded` | The venue's own order-to-trade / rate limit |

**`CancelReason` — why an order ended up cancelled:**

| Reason | Meaning |
|---|---|
| `Strategy` | You called `ctx.cancel()` |
| `IocRemainder` | The unfilled part of an `Ioc` order |
| `MassCancel` | A mass-cancel was issued |
| `Watchdog` | A watchdog timer fired |
| `Mmp` | Market-maker protection |
| `SessionLoss` | Connection to the venue was lost |
| `EndOfDay` | End-of-session cleanup |
| `Risk` | A risk trigger |

### 9.2 The transitions you will actually see

```
  submit()
     |
     +-- local gate fails -----> Denied                                [terminal]
     |
     +-- local gate passes ---> Submitted
                                    |
                                    +-- venue refuses -----> Rejected  [terminal]
                                    |
                                    +-- rests -------------> Accepted
                                    |                           |
                                    |            modify() -> PendingUpdate -> Accepted
                                    |            cancel() -> PendingCancel -> Canceled  [terminal]
                                    |                           |
                                    |            market trades through you
                                    |                           v
                                    +-- fills immediately -> PartiallyFilled -> ... -> Filled  [terminal]
```

A real `orders.csv` excerpt showing exactly this (from `order_lifecycle_demo`):

```
index,timestamp_ns,ist_time,order,client_order_id,strategy_id,state,order_price_rupees,fill_price_rupees,description
0,1787286923915582739,2026-08-21 10:05:23.915 IST,s1#0@0,1099511627776,0,Denied,261.20,,"denied: MAX_SINGLE_TXN_QTY"
1,1787286944257313039,2026-08-21 10:05:44.257 IST,s1#1@0,1099511627777,0,Submitted,263.40,,"submit: gates passed, forwarding to venue"
2,1787286944257813039,2026-08-21 10:05:44.257 IST,s1#1@0,1099511627777,0,Rejected,263.40,,"venue rejected: WouldCross"
3,1787286968100472974,2026-08-21 10:06:08.100 IST,s1#2@0,1099511627778,0,Submitted,261.70,,"submit: gates passed, forwarding to venue"
4,1787286968100972974,2026-08-21 10:06:08.100 IST,s1#2@0,1099511627778,0,Accepted,261.70,,resting
5,1787286989833718452,2026-08-21 10:06:29.833 IST,s1#2@0,1099511627778,0,PendingUpdate,261.70,,"modify requested"
6,1787286989834218452,2026-08-21 10:06:29.834 IST,s1#2@0,1099511627778,0,Accepted,262.40,,resting
7,1787287009961719895,2026-08-21 10:06:49.961 IST,s1#2@0,1099511627778,0,PendingCancel,262.40,,"cancel requested"
8,1787287009962219895,2026-08-21 10:06:49.962 IST,s1#2@0,1099511627778,0,Canceled,262.40,,"canceled: Explicit"
9,1787287095844041581,2026-08-21 10:08:15.844 IST,s1#3@0,1099511627779,0,Submitted,263.30,,"submit: gates passed, forwarding to venue"
10,1787287095844541581,2026-08-21 10:08:15.844 IST,s1#3@0,1099511627779,0,PartiallyFilled,263.30,263.30,"partially filled qty=100000 kind=Aggressive (leaves=380000)"
```

Notice the **500 microsecond gap** between `Submitted` and the venue's reply
(`...313039` -> `...813039`). That is the configured order round-trip latency,
and it is real — see §16.4.

Also notice row 10 is only the *first* `PartiallyFilled` for this order, not
the whole fill: a marketable order that sweeps several real price levels gets
one `PartiallyFilled`/`Filled` row **per level** now (2026-09-29 — see
§15.3), each with its own `fill_price_rupees`, not one row summarizing the
whole match.

(This excerpt predates the `(IST)` and `price=` columns added 2026-09-25 --
see §15.2 for the current exact format. The state sequence above is
unaffected.)

### 9.3 Passive vs aggressive fills

`FillRecord::kind` tells you which you got:

- **`FillKind::Passive`** — you were resting, and somebody traded into you.
  `queue_position_at_fill` is `Some(n)`: how much quantity was ahead of you in
  the queue at that price when you got hit. A large number means you were deep
  in the queue and got lucky.
- **`FillKind::Aggressive`** — you crossed the spread and took liquidity.
  `queue_position_at_fill` is `None` (you never queued).

Passive fills are the ones the simulator works hardest to get right. Your
order is placed at the back of the real queue that existed at that price. The
replayed market never contains *your* order, so the simulator infers a fill
from what the real market did. **Rules (corrected 2026-09-18, extended
2026-10-13):**

*From a real trade:*

- **A real order behind you at the same price trades** (even partially): you
  fill. The exchange could only reach that order by passing through you.
- **The market trades at a worse price than yours, on your side:** you fill.
  The exchange would have taken your better price first.
- **The trade names an order ahead of you:** that order is consumed, and you
  fill only once enough real volume has traded through everything in front of
  you.
- **A fill from a real trade is always your whole remaining order.** A real
  trade tells the simulator *whether* the market reached your queue position,
  not how much of an order it has never seen would have filled.

*From a real order reaching your price (2026-10-13):*

- **A real order arrives, or is modified, at a price that reaches yours**
  (a buy at or above your resting sell, a sell at or below your resting buy):
  it fills you at **your** price. On a real exchange it would have matched you
  on arrival; in the recording it never traded, because your order wasn't
  there, so no trade message would ever have filled you.
- **Real orders ahead of you come first:** real orders on your side at a
  better price, or at your price but queued before you, take the incoming
  quantity first. You get only what is left.
- **This fill can be partial:** the incoming order's quantity is known, so you
  fill `min(your remaining, what is left of it)`. A partly filled order keeps
  its place in the queue.

*Always:*

- **Your orders never remove or shrink real liquidity.** Real orders behind you
  still receive exactly what the recording shows, and a real order that filled
  you stays in the book at its recorded size.
- **One real order never fills you twice.** Whatever a real order gave you
  (either way above, or through your own aggressive order) is tracked, so it
  can never give you more than its own quantity in total.

Partial fills therefore happen on both sides: aggressive (your order crossing
and finding less liquidity than you asked for) and passive (a real order
reaching yours with less quantity than you are resting).

Earlier versions of the simulator only filled you when a single trade's size
overflowed the real order it named, which real MCX data almost never does, so
backtests showed almost no passive fills. If you have old results with very
few passive fills, they were affected. **Before 2026-10-13, a resting order
inside the spread could also be filled late or never** (a real order crossing
it filled it only when some later, unrelated trade happened): results for
strategies that rest inside the spread — targets, discounted bids, market
making — should be re-run. `report.txt`'s `--- venue fill audit ---` section
counts the new fills.

### 9.4 Tracking your own orders is your job, not qtrade's

qtrade tells you about every order transition. It does **not** keep track of
them for you, and it does not stop you from acting on an order at the wrong
moment: `cancel`/`modify` on an order in the wrong state return `Ok(())` and
silently do nothing (§6.2, §6.3). Knowing which of your orders are still live,
and what state each one is in, is the strategy's responsibility.

What that means in practice:

1. **Keep every `OrderTicket` `submit` gives you, with its last known
   `OrderState`.** Not just the ticket — the state is what tells you what you
   may do next.
2. **Update that state from the callbacks.** `on_order_update` delivers every
   transition (`update.resulting_state`); `on_fill` delivers quantities and
   prices. Match either one to your ticket with
   `ticket.id() == update.client_order_id`.
3. **Record in `on_order_update`/`on_fill`, act in a market-data callback**
   (`on_book`, `on_market_event`, `on_book_all_message` or `on_trade`). No
   orders can be placed, cancelled or modified from the update callbacks
   (§6.4); set state there, and do the `cancel`/`modify`/`submit` on the next
   market-data event. Pick one of those callbacks to drive order decisions:
   `on_book` and `on_market_event` fire together for the same change and
   `on_book_all_message` fires alongside them, so logic in two of them acts
   twice.
4. **Only call `cancel` when the state is open, and `modify` only when it is
   `Accepted` or `PartiallyFilled`.** While it is `Submitted`, `PendingUpdate`
   or `PendingCancel`, wait for the venue.
5. **An order is finished only when `state.is_terminal()`.** Only then clear
   the ticket, re-quote, or move your strategy to its next stage. `Submitted`
   is in flight, not free (§9).
6. **Decide what each terminal outcome means for your strategy.** qtrade has
   no default reaction to `Denied`, `Rejected`, a partial fill or a
   `Canceled`. Retry, back off, re-price or stop — that is a decision about
   your strategy, made from your own research.

A minimal shape for one tracked order:

```rust
use qtrade::{Ctx, InstrumentId, OrderEventRecord, OrderState, OrderTicket, Strategy};

#[derive(Clone, Copy)]
struct Tracked {
    ticket: OrderTicket,
    state: OrderState,
}

pub struct MyStrategy {
    entry: Option<Tracked>,
    // ...
}

impl Strategy for MyStrategy {
    fn on_order_update(&mut self, _ctx: &mut Ctx, update: &OrderEventRecord) {
        // Record only -- no submit/cancel/modify here (§6.4).
        if let Some(entry) = self.entry.as_mut() {
            if entry.ticket.id() == update.client_order_id {
                entry.state = update.resulting_state;
            }
        }
    }

    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, _seq: u64, _t: u64) {
        let Some(entry) = self.entry else {
            // no live order: decide whether to submit one
            return;
        };
        match entry.state {
            s if s.is_terminal() => {
                // Filled / Canceled / Rejected / Denied / Expired: finished.
                // Clear it, then decide what this outcome means for you.
                self.entry = None;
            }
            OrderState::Accepted | OrderState::PartiallyFilled => {
                // Resting at the venue: modify or cancel will act here.
                // e.g. ctx.cancel(entry.ticket) if the market moved away.
            }
            _ => {
                // Submitted / PendingUpdate / PendingCancel: a message is
                // in flight. Do nothing to this order until the venue replies.
            }
        }
    }
}
```

`ctx.order(entry.ticket.id())` (§5.5) returns the engine's current view of the
same order, including `state`, `filled_qty` and `leaves_qty`. Use it to read
quantities, or to double-check your own record; the tracking and the decisions
built on it are still yours.

Holding orders in a named-stage `enum State` (the pattern §11 uses) keeps this
manageable once a strategy has more than one order: each stage says which
tickets are live and what state it expects them to be in.

---

## 10. Logging from your strategy

Everything your strategy prints goes into `events.log`, interleaved in
timestamp order with qtrade's own component logs. That interleaving is the
single most useful debugging tool you have.

Use `logging::line(component, now_ns, tag, message)`:

```rust
use qtrade::logging;

tracing::info!("{}", logging::line(
    "MyStrategy",           // component name - use your struct's name
    Some(ctx.now()),        // Some(ns) for a timestamped line; None before replay starts
    "ENTRY",                // a short ALL-CAPS tag
    &format!("submitting BUY {} lots @ Rs {:.2}", 1, px.raw() as f64 / 100_000_000.0),
));
```

Most strategies in this tree define a small local macro to avoid repeating the
component name:

```rust
macro_rules! log {
    ($tag:expr, $($arg:tt)*) => {{
        tracing::info!("{}", logging::line("MyStrategy", Some(now_ns), $tag, &format!($($arg)*)))
    }};
}

log!("ENTRY", "submitting BUY {} lots @ Rs {:.2}", lots, px.raw() as f64 / RUPEE_RAW);
```

The resulting lines look like this:

```
t=1787286902453872508 (2026-08-21 10:05:02.453 IST) [OrderLifecycleDemo] SCRIPT: starting -- NATURALGAS bid Rs 263.20 / ask Rs 263.40, tick Rs 0.10
t=1787286923915582739 (2026-08-21 10:05:23.915 IST) [ExecutionEngine] Denied: client_order_id=1099511627776 venue_order_id=NA denied: MAX_SINGLE_TXN_QTY
t=1787286923915582739 (2026-08-21 10:05:23.915 IST) [ControlDispatcher] DISPATCH: on_order_update(client_order_id=1099511627776 state=Denied)
t=1787286923915582739 (2026-08-21 10:05:23.915 IST) [OrderLifecycleDemo] ORDER_UPDATE: client_order_id=1099511627776 state=Denied -- denied: MAX_SINGLE_TXN_QTY
```

You can see your own line, the engine's line, and the dispatcher's line for the
same event, all at the same nanosecond. That is how you find out *why*
something happened.

> **Do not log from inside a hot path unconditionally.** `on_book` fires
> hundreds of millions of times. Log only when your state machine actually does
> something. A strategy that logs every book update will produce a
> multi-gigabyte `events.log` and slow the run to a crawl.

---

## 11. A complete worked example

This is a full, self-contained strategy. It:

1. Subscribes to the front-month NATURALGAS future.
2. Waits until 10:05 IST.
3. Places a passive bid three ticks below the touch.
4. If the market moves away, follows it with `ctx.modify()`.
5. When it fills, immediately arms an exit.
6. Places the exit on the next book update, five ticks above the entry.
7. Logs everything.

Save it as `src/passive_follower.rs` in your own crate (the one with `qtrade`
in its `[dependencies]` — see §2), and declare `mod passive_follower;` in your
`main.rs`.

```rust
//! passive_follower -- a minimal but complete example strategy.
//!
//! Places one passive bid, follows the market with modify(), and exits
//! five ticks above the entry once filled.

use qtrade::logging;
use qtrade::{Book, BookState, Ctx, Depth, FillRecord, InstrumentId, Lots, OrderEventRecord, OrderType, Price, Qty, Side, StartCtx, Strategy, RAW_QTY_PER_LOT};

/// Passed straight through to `qtrade::run_backtest` (see §12) to decide
/// which instruments to resolve and load reference data for. Every name
/// you intend to `ctx.resolve()` must be here.
pub const UNDERLYINGS: &[&str] = &["NATURALGAS"];

const RUPEE_RAW: f64 = 100_000_000.0;

/// 10:05 IST on 2026-08-21. Change this to match your capture file's date.
const START_NS: u64 = 1_787_286_600_000_000_000 + 300 * 1_000_000_000;

/// How far below the touch we quote, and how far above entry we exit.
const ENTRY_OFFSET_TICKS: i64 = 3;
const EXIT_OFFSET_TICKS: i64 = 5;
const SIZE_LOTS: i64 = 1;

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
enum State {
    /// Waiting for START_NS.
    Waiting,
    /// Entry order is resting; we follow the market with modify().
    Quoting,
    /// Entry filled; place the exit on the next book update.
    ArmExit,
    /// Exit order is resting.
    Exiting,
    /// Done for the day.
    Finished,
}

pub struct PassiveFollower {
    instrument: Option<InstrumentId>,
    state: State,
    entry_id: Option<OrderTicket>,
    exit_id: Option<OrderTicket>,
    /// Where our entry order is currently resting, so we only modify when it moved.
    quoted_at: Option<Price>,
    /// The price we actually got filled at.
    entry_price: Option<Price>,
}

impl PassiveFollower {
    pub fn new() -> Self {
        PassiveFollower {
            instrument: None,
            state: State::Waiting,
            entry_id: None,
            exit_id: None,
            quoted_at: None,
            entry_price: None,
        }
    }

    /// This instrument's tick size in wire units, or 0 if refdata has no entry.
    fn tick(ctx: &Ctx, instrument: InstrumentId) -> i64 {
        ctx.refdata().get(instrument).map(|i| i.tick_size.raw()).filter(|t| *t > 0).unwrap_or(0)
    }

    /// This instrument's max single order size, in lots.
    fn max_lots(ctx: &Ctx, instrument: InstrumentId) -> i64 {
        ctx.refdata().get(instrument).map(|i| i.max_single_order_qty).filter(|q| *q > 0).unwrap_or(1)
    }
}

impl Strategy for PassiveFollower {
    // ---------------------------------------------------------------
    // on_start: the ONLY place you can subscribe. No Ctx, no orders.
    // ---------------------------------------------------------------
    fn on_start(&mut self, ctx: &mut StartCtx) {
        for name in UNDERLYINGS {
            // Panics loudly if `name` isn't real today (§4.1) -- nothing
            // to check, nothing to silently skip.
            let id = ctx.resolve(name);
            ctx.subscribe(id, Depth::Bbo);
            self.instrument = Some(id);
            tracing::info!("{}", logging::line(
                "PassiveFollower", None, "SUBSCRIBE",
                &format!("{name} -- front-month token id={}, depth=Bbo", id.0)));
        }
        tracing::info!("{}", logging::line(
            "PassiveFollower", None, "START", "armed -- first action at 10:05 IST"));
    }

    // ---------------------------------------------------------------
    // on_book: our decision point. Orders ARE allowed here.
    // ---------------------------------------------------------------
    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, _seq: u64, _packet_ts: u64) {
        // We may be woken for instruments we don't care about.
        if self.instrument != Some(instrument) {
            return;
        }
        if self.state == State::Finished {
            return;
        }

        let now_ns = ctx.now();
        if now_ns < START_NS {
            return;
        }

        macro_rules! log {
            ($tag:expr, $($arg:tt)*) => {{
                tracing::info!("{}", logging::line("PassiveFollower", Some(now_ns), $tag, &format!($($arg)*)))
            }};
        }

        // Never trade off a book we don't trust.
        let Some(book) = ctx.book(instrument) else { return };
        if book.state() != BookState::Ok {
            return;
        }
        let (Some(bid), Some(ask)) = (book.best_bid(), book.best_ask()) else { return };

        let tick = Self::tick(ctx, instrument);
        if tick <= 0 {
            return;
        }

        // Respect the exchange's max single order size.
        let lots = SIZE_LOTS.min(Self::max_lots(ctx, instrument));
        if lots <= 0 {
            return;
        }

        match self.state {
            State::Waiting => {
                // Passive bid, ENTRY_OFFSET_TICKS below the touch. Derived from
                // bid.price, which is already on the tick grid, so this is too.
                let px = Price::inr(bid.price.raw() - ENTRY_OFFSET_TICKS * tick);
                match ctx.submit(instrument, Side::Buy, OrderType::LimitDay(px), Lots(lots)) {
                    Ok(ticket) => {
                        log!("ENTRY", "submit BUY {lots} lot(s) LimitDay @ Rs {:.2} (bid Rs {:.2} / ask Rs {:.2})",
                             px.raw() as f64 / RUPEE_RAW, bid.price.raw() as f64 / RUPEE_RAW, ask.price.raw() as f64 / RUPEE_RAW);
                        self.entry_id = Some(ticket);
                        self.quoted_at = Some(px);
                        self.state = State::Quoting;
                    }
                    Err(e) => log!("ENTRY_ERR", "submit refused: {e:?}"),
                }
            }

            State::Quoting => {
                // Follow the market: if the touch moved, re-price our resting order.
                let want = Price::inr(bid.price.raw() - ENTRY_OFFSET_TICKS * tick);
                let Some(ticket) = self.entry_id else { return };

                // Only modify an order that is genuinely still working.
                let working = ctx.order(ticket.id()).map(|o| o.leaves_qty.0 > 0).unwrap_or(false);
                if !working {
                    return;
                }
                if self.quoted_at == Some(want) {
                    return; // nothing changed
                }

                // NOTE: modify() takes Qty (RAW units), not Lots.
                match ctx.modify(ticket, Qty::from_raw(lots * RAW_QTY_PER_LOT), Some(want)) {
                    Ok(()) => {
                        log!("FOLLOW", "modify client_order_id={} -> Rs {:.2} (was Rs {:.2})",
                             ticket.id(),
                             want.0 as f64 / RUPEE_RAW,
                             self.quoted_at.map(|p| p.0 as f64 / RUPEE_RAW).unwrap_or(0.0));
                        self.quoted_at = Some(want);
                    }
                    Err(e) => log!("FOLLOW_ERR", "modify refused: {e:?}"),
                }
            }

            State::ArmExit => {
                let Some(entry_px) = self.entry_price else { return };
                let px = Price::inr(entry_px.raw() + EXIT_OFFSET_TICKS * tick);
                match ctx.submit(instrument, Side::Sell, OrderType::LimitDay(px), Lots(lots)) {
                    Ok(ticket) => {
                        log!("EXIT", "submit SELL {lots} lot(s) LimitDay @ Rs {:.2} (entry was Rs {:.2})",
                             px.raw() as f64 / RUPEE_RAW, entry_px.raw() as f64 / RUPEE_RAW);
                        self.exit_id = Some(ticket);
                        self.state = State::Exiting;
                    }
                    Err(e) => log!("EXIT_ERR", "submit refused: {e:?}"),
                }
            }

            State::Exiting | State::Finished => {}
        }
    }

    // ---------------------------------------------------------------
    // on_fill: NOTIFICATION ONLY. No orders allowed here.
    // ---------------------------------------------------------------
    fn on_fill(&mut self, ctx: &mut Ctx, fill: &FillRecord) {
        let now_ns = ctx.now();
        tracing::info!("{}", logging::line(
            "PassiveFollower", Some(now_ns), "FILL",
            &format!("client_order_id={} {:?} {} lot(s) @ Rs {:.2} kind={:?} cost=Rs {:.2}",
                     fill.client_order_id,
                     fill.side,
                     fill.qty.raw() / RAW_QTY_PER_LOT,
                     fill.price.raw() as f64 / RUPEE_RAW,
                     fill.kind,
                     fill.cost.total_rupees)));

        // `fill.client_order_id` is a bare `ClientOrderId` (not a ticket --
        // see §5.2/§6.4), so compare against the stored ticket's `.id()`.
        if self.entry_id.map(|t| t.id()) == Some(fill.client_order_id) && self.state == State::Quoting {
            self.entry_price = Some(fill.price);
            // Just flip the flag -- on_book will actually place the exit.
            self.state = State::ArmExit;
        } else if self.exit_id.map(|t| t.id()) == Some(fill.client_order_id) {
            self.state = State::Finished;
        }
    }

    // ---------------------------------------------------------------
    // on_order_update: NOTIFICATION ONLY. No orders allowed here.
    // ---------------------------------------------------------------
    fn on_order_update(&mut self, ctx: &mut Ctx, update: &OrderEventRecord) {
        tracing::info!("{}", logging::line(
            "PassiveFollower", Some(ctx.now()), "ORDER_UPDATE",
            &format!("client_order_id={} state={:?} -- {}",
                     update.client_order_id, update.resulting_state, update.description)));
    }

    // ---------------------------------------------------------------
    // on_stop: the run is over. ctx.now() is 0 here. No orders allowed.
    // ---------------------------------------------------------------
    fn on_stop(&mut self, ctx: &mut Ctx) {
        let pnl = ctx.pnl();
        let pos = self.instrument.map(|i| ctx.position(i)).unwrap_or(0);
        tracing::info!("{}", logging::line(
            "PassiveFollower", None, "STOP",
            &format!("final state={:?} position={pos} lots gross=Rs {:.2} net=Rs {:.2}",
                     self.state, pnl.gross, pnl.net)));
    }
}
```

Optional but good practice — a short companion doc, `src/passive_follower.md`
in your own crate, in the style this project uses internally:

```markdown
# passive_follower

Quotes one passive lot three ticks below the NATURALGAS touch from 10:05 IST,
follows the market with `ctx.modify()`, and exits five ticks above the entry
once filled.

## What it watches
- Front-month NATURALGAS future, `Depth::Bbo`.

## What it does
Waiting -> Quoting -> ArmExit -> Exiting -> Finished.

## What it deliberately does not do
- No stop loss.
- No end-of-day flattening (impossible today: orders are not allowed in `on_stop`).
- Single instrument, single lot, no sizing logic.
```

---

## 12. Running your strategy: the library entry point

qtrade is a library now (`qtrade = "0.1"`). There is no `main.rs` inside the
qtrade repo to edit — the whole engine (config loading, mode selection,
building `Cache`/`ExecutionEngine`/`SimExchange`, the dual-clock replay loop,
writing `orders.csv`/`fills.csv`/`report.txt`) lives behind one function:

```rust
pub fn run_backtest<S: qtrade::Strategy + 'static>(
    config_path: &std::path::Path,
    strategy: S,
) -> Result<std::rc::Rc<std::cell::RefCell<S>>, String>
```

You call it from **your own crate's** `main.rs` (see §2). For `PassiveFollower`
from §11:

```rust
mod passive_follower;

use std::env;
use std::path::Path;
use std::process::ExitCode;

use passive_follower::PassiveFollower;

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    let Some(config_path) = args.get(1) else {
        eprintln!("usage: {} <config-file>", args.first().map(String::as_str).unwrap_or("my-strategy"));
        return ExitCode::FAILURE;
    };

    match qtrade::run_backtest(Path::new(config_path), PassiveFollower::new()) {
        Ok(_strategy) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
```

That's the whole integration. Three things worth knowing about this call:

### 12.1 There's no instrument list in this call — your `on_start` *is* the list

Older versions of this doc had `run_backtest` take a third argument,
`underlyings: &[&str]`, resolved *before* your strategy was even
constructed. That's gone. Instrument selection now happens entirely inside
your own `on_start` (§4) — `run_backtest` loads the day's full reference
data, runs `on_start` against it, and reads back whatever your strategy
actually called `ctx.subscribe()` on to learn the real tracked-instrument
set (the instrument filter, the `Instrument` records the execution engine
needs, all of it, built from that). If `on_start` subscribes to nothing at
all, `run_backtest` returns `Err("on_start subscribed to zero instruments --
nothing to replay")`.

This is what makes mixing Futures and Options (or several of either) in one
strategy possible — the old `&[&str]` parameter could only ever have named
Futures by underlying, with no way to add a strike or a right to the
request. See §4.3.

### 12.2 What you get back — and why there's no generic "end-of-run summary"

`run_backtest` returns `Rc<RefCell<S>>` — your own strategy instance, handed
back once the run is over — specifically so you can read whatever
*strategy-specific* state or instrumentation you want afterward. `run_backtest`
itself only ever calls `Strategy`'s own trait methods on it; it has no idea
`order_lifecycle_demo`'s own `round_trips()` (or any other concrete strategy's
own extra methods) exist, so it can't print a summary for you. If you want an
end-of-run summary, either:

- read it from the returned handle, in your own `main()`, after `run_backtest`
  returns (the pattern the shipped `qtrade` demo binary itself uses — see
  `qtrade/src/main.rs` in the qtrade repo), or
- write it from your strategy's own `on_stop()` into `events.log` (see §11) —
  needs nothing from the caller at all.

### 12.3 Multiple strategies, multiple binaries

There's no runtime strategy loader and `run_backtest` is generic over exactly
one `impl Strategy` per call — but nothing stops your own crate from having
several `[[bin]]` targets (or files under `examples/`), each constructing a
different strategy and calling `run_backtest` on its own. "One strategy per
run" is a fact about the function signature, not a limit on your crate.

### 12.4 Checklist

```
[ ] your own crate, `qtrade` in [dependencies]
[ ] your strategy struct + `impl qtrade::Strategy` with at least `on_start`
[ ] on_start resolves/queries + subscribes every instrument you need (§4)
[ ] exported `pub fn new() -> Self` (or any constructor you like)
[ ] your own `main.rs`: parse the config-path argument, call
    `qtrade::run_backtest(path, YourStrategy::new())`
[ ] cargo build --release
```

---

## 13. The config file — every key explained

A run is described by a TOML file. By convention these live in
`qtrade/configs/`, named after the strategy and the capture date.

### 13.1 A complete, real config

`qtrade/configs/order_lifecycle_demo_21_08_2026.toml`:

```toml
[run]
mode = "backtest"
session_id = 1
mcx_recorded_eobi_feed_directory = "/mnt/MCX_Recording_Files"
recording_date = "21_08_2026"
report_dir = "logs/qtrade"
order_outbound_latency_ns = 250000
order_inbound_latency_ns = 250000
max_feed_delta_ns = 250000000
log_level = "debug"

[deployment]
```

### 13.2 Required keys

These five must be present or the run aborts.

| Key | Type | Meaning |
|---|---|---|
| `mode` | string | `"backtest"` (normal) or `"research"` (§13.8 — same replay engine, unlocks `ctx.venue_book_for_debug` and LOB recording for troubleshooting). Any other value exits with an error — no live feed source exists in this codebase yet. |
| `session_id` | integer | Identifies this trading session. It is baked into the high bits of every `client_order_id` (`client_order_id = (session_id << 40) | counter`), so two runs with different `session_id`s can never produce colliding order ids. Also part of the real capture filename pattern (see §13.3). |
| `mcx_recorded_eobi_feed_directory` | string | Directory holding a day's real MCX capture files, flat (see §13.3). |
| `recording_date` | string | Which trading day to backtest, `DD_MM_YYYY` (e.g. `"21_08_2026"`) — matches the real capture-file/`CONTRACT` folder naming exactly. A malformed date is rejected at config-load time, before anything else runs. |
| `report_dir` | string | Parent directory for output. A **new timestamped subfolder** is created under it for every run. Relative paths are relative to your working directory. |

### 13.3 You never name a capture file — qtrade finds it from what you subscribed to

Older versions of this doc had you point `recording_path`/`recording_paths` at
one or more exact `.bin` filenames. That's gone, and it wasn't just a rename —
the old design asked you to already know something you generally can't: which
of MCX's several stream files carries a given instrument's data. Nothing told
you; you had to already know NATURALGAS lives on stream 4, or find out by
trial and error.

Here's how it actually works now. MCX's own real contract file carries a
`PartitionID` column per instrument — the same file this engine already loads
in full — and *that* is the real stream identifier (confirmed against real
data: NATURALGAS's `PartitionID` is `4`, exactly matching the real
`..._1_4.bin` file its data lives in). `run_backtest` runs your `on_start`
first (§4), learns which instruments you actually subscribed to, looks up
each one's real `PartitionID`, and constructs the exact file path itself:

```
<mcx_recorded_eobi_feed_directory>/mcx_feeder_Increment_capture_<recording_date>_<session_id>_<partition>.bin
```

If your strategy subscribes to instruments on several different streams, every
distinct partition needed gets its own file, automatically k-way merged in
timestamp order — the same multi-stream replay machinery this engine already
had, just fed a list it built for you instead of one you had to enumerate.

**If a needed file isn't in `mcx_recorded_eobi_feed_directory`, the run fails immediately, naming
the exact missing file and which partition/instrument needed it** — same
"never silently proceed short of what was asked for" rule as instrument
resolution (§4.1), applied one layer up: a subscribed instrument either has
real, present data to replay, or the run stops before wasting your time.

Reference data works the same way: `<mcx_contract_directory>/<recording_date>/
MCXScrips.bcp` is loaded directly, not sniffed from a filename — point at a
different day and everything (front-month resolution, tick sizes, max order
sizes, price bands, which stream each instrument is even on) follows
automatically. `mcx_contract_directory` defaults to `<mcx_recorded_eobi_feed_directory>/CONTRACT` (true on
this machine's real layout — `CONTRACT/` sits right alongside the flat
capture files) but is a real, visible config key, not a silent assumption —
override it (§13.4) if another site's layout genuinely differs.

### 13.4 Optional keys and their defaults

| Key | Type | Default | Meaning |
|---|---|---|---|
| `mcx_contract_directory` | string | `<mcx_recorded_eobi_feed_directory>/CONTRACT` | Where `<recording_date>/MCXScrips.bcp` (and, if present, `CME_Contract`) lives. See §13.3. |
| `mcx_bcp_path` | string | `<mcx_contract_directory>/<recording_date>/MCXScrips.bcp` | Overrides the whole derived join, for a site where `MCXScrips.bcp` genuinely lives somewhere else. |
| `mcx_recorded_snapshot_feed_directory` | string | same directory as the increment capture file(s) | Directory holding the paired `..._snapshot_capture_...bin` files. Override only if snapshot captures are archived separately from increment captures. |
| `cme_contract_path` | string | `<mcx_contract_directory>/<recording_date>/CME_Contract` | CME's own real (small) local instrument list — loaded automatically if present, whether or not your strategy subscribes to a CME instrument. Not required to exist; a day with no CME data simply reports "no CME instruments today." |
| `cme_recorded_feed_directory` | string | *(none — required only if you subscribe to a CME instrument)* | Directory holding that day's decrypted CME market-data stream, `cme_feeder_<recording_date>.bin`. A different key from `cme_contract_path` on purpose: instrument *identity* (small, always loaded) and the *data* itself (large, opt-in) come from different places. |
| `dgcx_contract_path` | string | `<mcx_contract_directory>/<recording_date>/DGCX_Contract` | DGCX's instrument list (one line for DINR). Loaded automatically if present. **Refused if its expiry had already passed on the recording date**, so override this key with a corrected copy when the day's file is stale. |
| `dgcx_recorded_feed_directory` | string | *(none — required only if you subscribe to a DGCX instrument)* | Directory holding `dgcx_feeder_capture_<recording_date>.bin`. Same opt-in rule as `cme_recorded_feed_directory`. |
| `recorder_clock_is_tai` | `true`/`false` | `false` | Set `true` for MCX/CME captures recorded from `15_09_2026` on: the recorder then stamps raw TAI clock time (37 s ahead of UTC) and qtrade converts it. Leave `false` for older days. **Never applies to DGCX**, whose recorder clock is already UTC. A capture that mixes clock sources within one file (seen on `16_09_2026` MCX stream 2) fails the run at the first record. |
| `max_outer_records` | integer | `0` | Stop after this many records from the capture file. `0` means no limit (full day). **Set this to something small like `2000000` for your first runs** — a full day takes minutes and hundreds of millions of messages. |
| `order_outbound_latency_ns` | integer | `0` | Nanoseconds from your `submit()` call to the venue seeing it. |
| `order_inbound_latency_ns` | integer | `0` | Nanoseconds from the venue's reply to you seeing it. |
| `max_feed_delta_ns` | integer | `250000000` | Sanity bound on the gap between the exchange clock and the capture clock. A packet whose two timestamps differ by more than this is treated as suspect. 250 ms by default. |
| `log_level` | string | `"normal"` | `"normal"` or `"debug"`. Anything else is an error. `"debug"` adds per-component dispatch tracing to `events.log`. |
| `max_feed_stdout_lines` | integer | `200` | Cap on feed lines printed to stdout. Only meaningful for observer strategies like `limit_order_book_generator` that print a book feed. |
| `brokerage_per_lot` | number | `0.0` | Flat clearing/brokerage charge, rupees per lot, both sides of every fill. Default `0.0` models a broker (who pays no brokerage to itself); set it to model a real client's brokerage cost instead. Every other cost-stack rate (exchange fee, SEBI fee, CTT, stamp duty, GST) is fixed by regulation, not exposed here — see `references/tax_circulars/README.md` in the engine repo for where they come from. |
| `include_statutory_tax` | `true`/`false` | `false` | Adds a `statutory_tax` column (`sebi_fee + ctt + stamp_duty + gst`) to `tax_report.csv`, §15.4. Pure derived subtotal, no new information — off by default, set `true` for a run/team that wants the pre-computed split. |
| `session_start` | `"HH:MM:SS"` IST, or a bare epoch-nanosecond integer | *(none — no lower bound)* | 2026-09-25. Engine-enforced, session-wide: any `ctx.submit()` before this instant is denied (`DenyReason::OutsideSessionWindow`), before it ever reaches the venue — the strategy doesn't need to check this itself. An `HH:MM:SS` string combines with `recording_date`; a bare integer is used as raw epoch ns directly. Both forms resolve to the same value either way — use whichever is more convenient. |
| `session_end` | `"HH:MM:SS"` IST, or a bare epoch-nanosecond integer | *(none — no upper bound)* | Same gate as `session_start`, at the other end. **Also stops the replay itself** once simulated time passes it (separate from the gate — the gate alone wouldn't make a run any shorter, since the replay would otherwise keep processing the rest of the day for no benefit). `session_start`/`session_end` boundaries are both inclusive. An error at load time if `session_start` resolves after `session_end`. |
| `feed_cache` | `true`/`false` | `true` | Keeps a local copy of the day's MCX data for your strategy's instruments, and replays from it when you run the same day and instruments again: same results, no network read. A run states where its data came from in `report.txt` (`--- feed source ---`). `false` always reads the original recordings. |
| `feed_cache_directory` | string | `".qtrade_cache"` | Where that copy is kept, relative to where you run. Put it on a local disk. About 14 GB per day for a future plus 14 options; nothing is deleted automatically. |
| `strategy_params` | string | *(none)* | Your strategy's params file (§13.9). Required if your strategy declares parameters; an error if it declares none. |

### 13.8 Troubleshooting: `research` mode and the LOB viewer

`mode = "research"` runs the identical replay engine `"backtest"`
does — same Scheduler, same Cache/SimExchange split, same everything — with
one thing unlocked: `ctx.venue_book_for_debug` (§5.9) stops panicking, and
every real change to either book (Cache's and SimExchange's, independently)
gets recorded to a pair of Parquet files **per instrument actually
tracked**, under the run's own output folder:

```
logs/qtrade/<timestamp>/lob/
├── cache_NATURALGAS_FUT_561496.parquet   # what the strategy's ctx.book() saw
└── sim_NATURALGAS_FUT_561496.parquet     # what SimExchange's own book actually had
```

(a strategy tracking several instruments — MCX and CME side by side, or
several MCX contracts — gets one such pair for each, not one shared pair).
Open them with `tools/lob_viewer/index.html` (a single offline page, no
server required beyond the local one its own README describes) — pick the
right pair, drag the seek bar, and compare the two books side by side at any
point in the run. The gap you'll sometimes see between them is real: `Cache`
is always built on `recorder_ts`, which genuinely lags `SimExchange`'s own
`exchange_ts` — that's the honest delay a live strategy would actually
experience, and it's very often the answer to "why didn't this fill the way
I expected."

Nothing about this mode changes what your strategy does — the same compiled
strategy runs under `"backtest"` for real results and under
`"research"` to investigate one. Switch the config's `mode` back to
`"backtest"` once you're done; a debug session's recordings are for your eyes
only, never a substitute for a real run's own numbers.

### 13.5 The latency settings — use them

The defaults are **zero**, which is not realistic. A zero-latency backtest lets
you react to a book update and be filled before anyone else could have moved,
which flatters every strategy that reacts to fast information.

`250000` ns each way (250 µs out, 250 µs back = **500 µs round trip**) is the
value used in the reference configs and is a defensible starting point for MCX
co-located order entry. Set both:

```toml
order_outbound_latency_ns = 250000
order_inbound_latency_ns  = 250000
```

You will see this directly in `orders.csv`: the gap between your `Submitted`
line and the venue's `Accepted`/`Rejected` line is exactly the round trip.

### 13.6 `[deployment]`

The section is parsed and must be present, but has no required keys today.
Leave it empty:

```toml
[deployment]
```

### 13.7 A recommended config for your first run

```toml
[run]
mode = "backtest"
session_id = 1
mcx_recorded_eobi_feed_directory = "/mnt/MCX_Recording_Files"
recording_date = "21_08_2026"
report_dir = "logs/qtrade"

# stop after ~2M records so the run finishes in seconds while you iterate
max_outer_records = 2000000

# realistic 500us round trip
order_outbound_latency_ns = 250000
order_inbound_latency_ns  = 250000

max_feed_delta_ns = 250000000
log_level = "debug"

[deployment]
```

> **The recording drive is read-only.** Never write, move, or delete anything
> under `/mnt/`. `report_dir` must point somewhere inside your own workspace.

### 13.9 Your strategy's params file

Your settings can live in a TOML file instead of constants in your code. Changing them is then an edit to that file and a re-run of the **same binary**: no rebuild.

**qtrade knows nothing about your parameters.** You declare them and give them meaning; qtrade checks the file against your declaration and hands you the values.

**How a run flows:**

```
config.toml
  [run] strategy_params = "params/normal.toml"
          │
          ▼
qtrade reads the params file (TOML)                  ← before any market data is read
          │
          ▼
qtrade compares its keys with strategy.declare_params()
   no file / missing key / unknown key  ──▶  run stops, listing the declared parameters
          │
          ▼
strategy.apply_params(&params)
   reads each value (integer, float, text, bool, list),
   checks it, converts it to the strategy's own types,
   keeps it in its own fields
   Err("…")  ──▶  run stops, with that message and the declared list
          │
          ▼
strategy.on_start(ctx)                               ← can already use the values
          │                                            (e.g. to choose what to subscribe to)
          ▼
replay: on_book, on_fill, … use the stored values
          │
          ▼
report.txt: --- strategy params --- (file, values, as written)
            run identity: … params_hash=0x…
```

**1. Declare them** in your `impl Strategy`:

```rust
use qtrade::{ParamSpec, Params};

fn declare_params(&self) -> Vec<ParamSpec> {
    vec![
        ParamSpec::new("lots", "integer, 1 to 50", "lots per trade"),
        ParamSpec::new("prob_threshold", "decimal, 0.5 to 1.0", "minimum probability to enter"),
        ParamSpec::new("target_mode", "one of: premium, future", "how a trade exits"),
    ]
}
```

**2. Receive them** (called before `on_start`, so `on_start` can use them):

```rust
fn apply_params(&mut self, p: &Params) -> Result<(), String> {
    let lots = p.integer("lots")?;                 // error names the parameter if it's not an integer
    if !(1..=50).contains(&lots) {
        return Err(format!("`lots` must be 1 to 50, got {lots}"));
    }
    self.lots = Lots(lots);
    self.prob_threshold = p.float("prob_threshold")?;
    self.target_mode = match p.text("target_mode")? {
        "premium" => TargetMode::Premium,
        "future" => TargetMode::Future,
        other => return Err(format!("`target_mode` must be premium or future, got {other:?}")),
    };
    Ok(())
}
```

Getters: `integer`, `float` (also accepts `2`), `text`, `bool`, `list`. Your own checks return `Err("…")`.

**3. Write the file**, flat `name = value` lines:

```toml
# conservative
lots           = 5
prob_threshold = 0.75
target_mode    = "premium"
flatten_time   = "23:00:00"   # times as text, in quotes
```

**4. Point the run at it** in `config.toml`: `strategy_params = "params/conservative.toml"`.

**Recommended: turn each value into your own type (a value object).** qtrade hands you TOML's basic values; what you turn them into in `apply_params` is your code, and qtrade never sees it. Wrapping each in a small type whose constructor does the check means the check can't be skipped, and the compiler stops you from mixing units (ticks where lots are expected, seconds where nanoseconds are). Use qtrade's own value objects where they fit (`Lots`, `Price`).

```rust
/// A number of ticks, never negative.
#[derive(Debug, Clone, Copy)]
struct Ticks(i64);

impl Ticks {
    fn new(name: &str, v: i64) -> Result<Self, String> {
        if v < 0 {
            return Err(format!("`{name}` must be 0 or more ticks, got {v}"));
        }
        Ok(Ticks(v))
    }
    /// The raw price offset for this many ticks of `tick` (from ctx.refdata()).
    fn offset(self, tick: Price) -> i64 {
        self.0 * tick.raw()
    }
}

// in apply_params:
self.hedge_slip = Ticks::new("hedge_slip_ticks", p.integer("hedge_slip_ticks")?)?;
```

**Prices from a params file: prefer ticks.** An order price must be an exact multiple of the instrument's tick size. **qtrade never rounds a price:** an off-tick order is `Denied` with `TICK_SIZE`, as a real broker or exchange would refuse it. Getting the price right is your strategy's job. The trap: a rupee amount written as a decimal (`stop_rupees = 1.15`) and converted with float maths (`1.15 * 100_000_000.0`) gives `114_999_999.99…`, one unit short of ₹1.15 once made a whole number, so the order is denied. Safer, in order of preference:
- **write it in ticks**, as an integer (`stop_ticks = 15`), and multiply by `tick_size.raw()` from `ctx.refdata()`;
- or write rupees as **text** (`"1.15"`) and parse the digits exactly into the raw integer (no float maths);
- if you must use a float, round to the nearest raw unit and check the result is on the tick grid before submitting.

**Rules:**
- **No defaults.** Every declared parameter must be in the file.
- **A key you didn't declare is an error**, with a "did you mean" hint, so a typo can't silently change your run.
- All errors stop the run **before any data is read**, and list your declared parameters.
- Sections (`[name]`) and unquoted times aren't accepted.

**In `report.txt`:** a `--- strategy params ---` section shows the file, its values and a `params_hash`, which also appears on the run identity line. The hash covers the values only, so comments and line order don't change it.

**Listing your parameters:** `qtrade::describe_params(&strategy)` (text) and `qtrade::describe_params_json(&strategy)` (JSON). For example, in your `main.rs`, print one of them when the program is started with `--describe-params`.

---

## 14. Terminal commands — running your strategy

These commands run from **your own crate's** root (see §2) — the one with
`qtrade` in `[dependencies]`, not the qtrade repo itself.

### 14.1 Build

```bash
cd my-strategy
cargo build --release
```

### 14.2 Run

```bash
./target/release/my-strategy configs/passive_follower_21_08_2026.toml
```

The single argument is the path to your config file (whatever your own
`main.rs` does with `args.get(1)` — see §12).

Or, in one step:

```bash
cargo run --release -- configs/passive_follower_21_08_2026.toml
```

(The `--` separates cargo's own arguments from your program's.)

> **Just want to run the shipped demo, no strategy of your own yet?** Inside
> the qtrade repo itself: `cd qtrade && cargo build --release &&
> ./target/release/qtrade <config-file>` — runs `order_lifecycle_demo`, the
> one strategy compiled into that binary. Good for confirming your setup
> works before writing anything.

### 14.3 What you will see on stdout

The shape of it (line formats are real; the specific numbers below are
illustrative — yours depend on your capture file and strategy):

```
refdata: 16695 instruments loaded
resolved 1 real stream(s) from PartitionID for 1 tracked instrument(s):
  /mnt/MCX_Recording_Files/mcx_feeder_Increment_capture_21_08_2026_1_4.bin
subscribed 1 instrument(s), filter admits 1 native ids, 1 resolved for order entry
  NATURALGAS FUT: native id 561496

run output folder: logs/qtrade/20260903_143122

... replay progress ...

--- summary ---
outer records processed: 12874331
events (decoded messages) processed: 466349510
elapsed: 184.22s (69884 records/s, 2531661 messages/s)
final NATURALGAS FUT (as seen by cache): bid=263.20 x 12 ask=263.40 x 8 state=Ok

--- report (Tier 1) ---
=== qtrade run report (Tier 1) ===
...

logs written:
  logs/qtrade/20260903_143122/events.log  (component-level event trail, level=Debug)
  logs/qtrade/20260903_143122/orders.csv  (11 order events)
  logs/qtrade/20260903_143122/fills.csv  (2 fills)
  logs/qtrade/20260903_143122/report.txt
```

### 14.4 Useful follow-ups

```bash
# jump to the newest run
cd logs/qtrade/$(ls -t logs/qtrade | head -1)

# the headline numbers
cat report.txt

# your order's whole life
grep 1099511627778 orders.csv

# only your strategy's own log lines, in order
grep '\[PassiveFollower\]' events.log

# everything that happened around one nanosecond timestamp
grep -n 1787286944257 events.log
```

### 14.5 Running the test suite

Your own crate only compiles against qtrade's public API surface — you have no
occasion to run qtrade's own internal test suite (`cargo test --release`
inside the qtrade repo) unless you're contributing to qtrade itself, not just
writing a strategy against it.

### 14.6 Typical iteration loop

From your own crate's root:

```bash
cargo build --release \
  && ./target/release/my-strategy configs/passive_follower_21_08_2026.toml \
  && cat "logs/qtrade/$(ls -t logs/qtrade | head -1)/report.txt"
```

With `max_outer_records` set small, this cycle is a few seconds.

---

## 15. Reports — the five output files and every field in them

Every run creates **one new timestamped folder** under `report_dir`:

```
logs/qtrade/20260903_143122/
├── events.log       the full interleaved event trail (biggest, most useful for debugging)
├── orders.csv       every order-state transition — plain CSV (2026-09-29)
├── fills.csv        every fill — plain CSV (2026-09-29)
├── tax_report.csv   every fill's cost broken into its six components (§15.4) — plain CSV
└── report.txt       the Tier 1 summary — the headline numbers
```

The folder name is the run's start time in IST (`YYYYMMDD_HHMMSS`). Runs never
overwrite each other, so you can compare two runs side by side.

**`orders.csv`, `fills.csv`, and `tax_report.csv` are all plain CSV** — a
header row naming every column, then one row per record, no banner, no
footer, nothing that would break a straightforward `pd.read_csv()` call.
Before 2026-09-29 these were `orders.log`/`fills.log` — `key=value` text with
a decorative banner top and bottom (like `events.log` and `report.txt` still
have) — not loadable into pandas or a spreadsheet without a bespoke parser,
and not genuinely column-aligned either. Renamed to `.csv` the same day, once
their content actually became real CSV. `events.log` stays as free-form text
by design (§15.1: different components log entirely different shapes of
line, so there's no single row schema to give it); `report.txt` stays a
narrative summary. `report.txt` prints the backtest's real wall-clock
("system") time — how long the run itself took, not simulated market time —
near its close.

> If your strategy never submits an order, `orders.csv`, `fills.csv` and the
> body of `report.txt` are legitimately empty, and `tax_report.csv` has just
> its header row. That is not a bug — the pure observer strategy produces
> exactly that.

### 15.1 `events.log` — the interleaved event trail

Every component writes here, in strict timestamp order, with the component
name in brackets. This is where you find out *why* something happened. Format
and content were covered in §10.

Written live during the run. Size scales with how much you log — see the
warning in §10.

### 15.2 `orders.csv` — every order-state transition

```
index,timestamp_ns,ist_time,order,client_order_id,strategy_id,state,order_price_rupees,fill_price_rupees,description
0,1787286968100472974,2026-08-21 10:00:00.100 IST,s1#3@0,1099511627778,0,Submitted,263.30,,"submit: gates passed, forwarding to venue"
1,1787286968100972974,2026-08-21 10:00:00.100 IST,s1#3@0,1099511627778,0,Accepted,263.30,,resting
2,1787286989833718452,2026-08-21 10:00:21.833 IST,s1#3@0,1099511627778,0,PendingUpdate,263.30,,modify requested
```

| Column | Meaning |
|---|---|
| `index` | Row number, 0-based (2026-09-29). |
| `timestamp_ns` / `ist_time` | Nanoseconds since epoch, and the same instant rendered `YYYY-MM-DD HH:MM:SS.mmm IST`. |
| `order` | `s<session>#<counter>@<strategy>` — the same identity as `client_order_id`, just readable at a glance, with the owning strategy's id attached (the `@0` part). |
| `client_order_id` | The raw id (`ticket.id()`) `ctx.submit()`'s `OrderTicket` carries. Filter on this to see one order's entire life. |
| `strategy_id` | The strategy that owns this order, as its own column (2026-09-29 — previously only embedded inside `order`). |
| `state` | The `OrderState` after this transition — see §9. |
| `order_price_rupees` | The order's own `working_price` at this event, in rupees. Empty only for a still-unrested `MarketToLimit` order, which has no fixed price yet. |
| `fill_price_rupees` | The real match price, in rupees — **only non-empty on a `Filled`/`PartiallyFilled` row**, empty for every other transition. Split from `order_price_rupees` (2026-09-29): can legitimately differ from it on price improvement — see §15.3. |
| `description` | The human-readable reason (`OrderEventRecord::description`), quoted. |

One row per transition, in time order across all orders. To follow one order,
filter on its `client_order_id`.

### 15.3 `fills.csv` — every fill

```
index,fill_id,timestamp_ns,ist_time,order,client_order_id,strategy_id,instrument_id,side,order_price_rupees,fill_price_rupees,qty_lots,kind,queue_position_at_fill,spread_improving,cost_rupees
0,0,1787286968100972974,2026-08-21 10:00:00.100 IST,s1#3@0,1099511627779,0,561496,Buy,263.32,263.30,42.0,Aggressive,,true,1272.3096
1,1,1787286968105119302,2026-08-21 10:00:00.105 IST,s1#4@0,1099511627780,0,561496,Sell,263.20,263.20,1.0,Aggressive,,false,56.6105
```

| Column | Meaning |
|---|---|
| `index` | Row number, 0-based (2026-09-29). |
| `fill_id` | Sequential, unique within the run. |
| `timestamp_ns` / `ist_time` | The fill's own timestamp, nanoseconds since epoch, and the same instant rendered `YYYY-MM-DD HH:MM:SS.mmm IST`. |
| `order` | `s<session>#<counter>@<strategy>` — same identity as `client_order_id`, readable at a glance, owning strategy attached. |
| `client_order_id` | Which of your orders this fill belongs to (a bare `ClientOrderId` — compare against your stored `OrderTicket`'s `.id()`, or feed it straight into `ctx.order()`). |
| `strategy_id` | The owning strategy, as its own column. |
| `instrument_id` | The MCX token. |
| `side` | Your side. `Buy` means you bought. |
| `order_price_rupees` | What the order asked to trade at (its own `working_price`), in rupees. |
| `fill_price_rupees` | The real matched price, in rupees. **Can legitimately differ from `order_price_rupees`** — see below. |
| `qty_lots` | Filled quantity **in lots**, one decimal place (`42.0` = 42 lots). |
| `kind` | `Passive` (you were resting) or `Aggressive` (you crossed). |
| `queue_position_at_fill` | How much quantity was ahead of you in the queue when you filled. Empty for aggressive fills, which never queued. |
| `spread_improving` | `true` if your order improved the touch when submitted. |
| `cost_rupees` | Total cost charged for **this fill alone** — see §15.4. |

**`order_price_rupees` and `fill_price_rupees` can legitimately differ, and
often should.** For a passive fill they're always equal — a resting order
only ever fills at its own posted price. For an aggressive fill (`Ioc`,
marketable `LimitDay`, or `MarketToLimit`) they can differ: the order may
fill at a *better* price than its own limit if the book had better liquidity
available. Before 2026-09-29, every aggressive fill was reported at the
order's own limit regardless of what it actually matched at — a real bug,
not a feature, that silently overstated cost and understated P&L on every
such fill. **One row per real price level a sweep crossed, not one per
order**: a marketable order that fills across three price levels produces
three rows, each with that level's own real `fill_price_rupees`.

**Markouts** are recorded on each `FillRecord` in memory (`fill.markouts`) but
are summarised in `report.txt` rather than printed per-fill here. A markout is
"how had the price moved N nanoseconds after my fill?" — a direct measure of
adverse selection. qtrade measures two horizons by default: **1 ms and 5 ms**
after the fill.

### 15.4 The `Cost` breakdown — what those numbers actually are

`Cost` is the same struct you get from `ctx.cost()` pre-trade and from
`fill.cost` after the fact.

```rust
pub struct Cost {
    pub exchange_txn_charge: f64,  // MCX's own transaction charge
    pub sebi_fee: f64,             // SEBI turnover fee
    pub ctt: f64,                  // Commodities Transaction Tax (SELL side only)
    pub stamp_duty: f64,           // state stamp duty (BUY side only)
    pub gst: f64,                  // GST on brokerage + exchange charges
    pub brokerage: f64,            // your broker's commission
    pub total_rupees: f64,         // the sum of the above
}
```

**These are taxes and fees, not slippage.** They are large on MCX and they are
charged on **turnover** (`price × filled qty in lots × contract multiplier`,
recalculated fresh per leg — see `references/tax_circulars/README.md`
"How turnover is calculated" for the full formula and a worked example), not
on profit. In the sample above, one 42-lot NATURALGAS buy at Rs 263.30 cost
**Rs 1,272.31** — because 42 lots of NATURALGAS is a turnover of several crore
rupees, and CTT/stamp duty/exchange charges are all basis points of that.

This is why `report.txt` can show `gross_pnl=-125` alongside
`net_pnl=-1453.92`: the trade itself lost Rs 125, and costs took the other
Rs 1,328.92. **A strategy that ignores costs will look profitable in `gross`
and lose money in reality.** Always read `net_pnl`, and use `ctx.cost()` before
you trade to check the edge is bigger than the friction.

Note the asymmetry: **CTT is charged on sells only, stamp duty on buys only.**
A round trip pays both, at different rates, so it is not simply "double one
side's cost." Brokerage is a flat per-lot amount and defaults to zero (this
project's own default posture models a broker; set
`[run].brokerage_per_lot` in the config to model a real client instead, §13.4).
Everything else is a rate applied to turnover, and GST is applied on top of
exchange charges + SEBI fee + brokerage — never on CTT, stamp duty, or the
turnover itself.

**Rates are real, sourced ones, not placeholders** (corrected 2026-09-22 —
see `references/tax_circulars/README.md` in the engine repo for exactly which
regulator document or corroborating source backs each figure, including live
links to every circular):

| Component | Default | Source |
|---|---|---|
| `exchange_txn_rate` | 0.000021 of turnover | MCX/F&A/233/2026, Rs 2.10/lakh, eff. 1 Oct 2024 |
| `sebi_fee_rate` | 0.000001 of turnover | SEBI turnover fee, Rs 10/crore, non-agricultural commodity derivatives |
| `ctt_rate` | 0.0001 of turnover (**sell side only**) | Commodity Transaction Tax, non-agricultural commodities |
| `stamp_duty_rate` | 0.00002 of turnover (**buy side only**) | Indian Stamp Act as amended by the Finance Act 2019, Commodity Futures row |
| `gst_rate` | 0.18, applied to exchange charge + SEBI fee + brokerage | SEBI circular SEBI/HO/GSD/TAD/CIR/P/2022/0097, eff. 18 Jul 2022 |
| `brokerage_per_lot` | Rs 0.00 flat per lot (configurable, §13.4) | This project models a broker, not a retail client |

**`tax_report.csv` is this same breakdown, one row per fill** (Tier 2 data,
D26 — the design already defines per-fill "realised cost from D23" as part
of Tier 2, this is just that data as its own file instead of folded into
`fills.csv`'s single `cost_rupees` total):

```
fill_id,timestamp_ns,ist_time,strategy_id,instrument_id,side,price_rupees,qty_lots,
exchange_txn_charge,sebi_fee,ctt,stamp_duty,gst,brokerage,total_rupees
0,1789443000170936422,2026-09-15 09:00:00.170 IST,1,565899,Buy,9843.000000,1.000000,
20.670300,0.984300,0.000000,19.686000,3.897828,0.000000,45.238428
```

By default that's the whole file — six real components plus `total_rupees`,
nothing derived. Set `[run].include_statutory_tax = true` (§13.4) to add one
more column, `statutory_tax = sebi_fee + ctt + stamp_duty + gst`: the same
split useful for separating "government levy" from "exchange fee +
brokerage," at the cost of one column that's a pure sum of four others
already in the file. Off by default — it added confusion for at least one
reader without buying new information, so it's opt-in rather than assumed
wanted. Every number is full `f64` precision, not rounded — sum the column
yourself if you want a rounding policy other than the raw sum (see the note
on raw-sum vs round-then-sum in `references/tax_circulars/README.md`'s
worked example).

**The file's own total is checked against `report.txt`'s `total_cost` on
every run, unconditionally, the same way FR-B24's simulator invariants are**
(`lib.rs`, right before `report.txt` is written): these are two genuinely
different code paths over the same fills — this file re-sums every stored
`FillRecord.cost` just now, `report.txt`'s figure comes from `Portfolio`'s
own running total, updated fill-by-fill as the run happened. If they ever
disagree, that's a real accounting bug, and the run panics loudly rather than
silently shipping two numbers that quietly stopped matching.

### 15.5 `report.txt` — the Tier 1 summary

**The top of every `report.txt` is the config that produced it** (2026-09-21):
the config file exactly as it was read at startup (comments included), then
the resolved `[run]` values with every default filled in. So any report can be
traced back to the exact settings it ran with, even if the config file has
changed since.

A real one, end to end:

```
=== qtrade run report (Tier 1) ===
run identity: config_hash=0xb1bad96c0e2d4886 build_hash=phase1-execution-v0
--- firm level ---
gross_pnl=-125.0000 net_pnl=-1453.9202 realized=-125.0000 unrealized=0.0000 total_cost=1328.9202
inventory: InstrumentId(561496)=41
--- per-strategy ---
strategy=1 gross_pnl=-125.0000 net_pnl=-1453.9202 realized=-125.0000 unrealized=0.0000 cost=1328.9202
--- OTR ---
local: admitted=4 rejected=0 | venue: admitted=5 rejected=0
--- messages ---
new_order_attempts=5 denied=1 submitted_to_venue=4 cancel_requests=2 modify_requests=1 market_events_applied=466349510
--- terminal state counts ---
denied=1 rejected=1 filled=1 canceled=2 expired=0
--- markout ---
horizon_ns=1000000 observations=0 mean_raw_price_units=0.0000
horizon_ns=5000000 observations=0 mean_raw_price_units=0.0000
```

Section by section:

**`run identity`**

| Field | Meaning |
|---|---|
| `config_hash` | A hash of the config that produced this run. Two runs with the same hash used identical settings. Use it to prove you are comparing like with like. |
| `build_hash` | Identifies the qtrade build. |

**`--- firm level ---`** — totals across everything (today, one strategy, so
this equals the per-strategy line).

| Field | Meaning |
|---|---|
| `gross_pnl` | Rupees, before costs. `realized + unrealized`. |
| `net_pnl` | Rupees, after costs. **This is the number that matters.** `gross_pnl - total_cost`. |
| `realized` | P&L on positions you have closed. |
| `unrealized` | Mark-to-market on what you are still holding at the end of the run. |
| `total_cost` | Every tax, fee and commission charged, summed. See §15.4. |
| `inventory:` | Your open position per instrument, **in lots**, at the end of the run. `InstrumentId(561496)=41` means you finished 41 lots long. A non-zero inventory means you did not flatten. |

**`--- per-strategy ---`** — one line per strategy, same fields.

**`--- OTR ---`** — order-to-trade ratio accounting, in two places.

| Field | Meaning |
|---|---|
| `local: admitted / rejected` | How many messages our own pre-trade OTR governor let through vs blocked. A rejection here shows up as `DenyReason::LocalOtrOrRate`. |
| `venue: admitted / rejected` | The same at the simulated venue. A rejection here is `RejectReason::OtrOrRateExceeded`. |

Exchanges penalise members who send many orders per trade. Non-zero rejections
mean you are messaging too aggressively and would be penalised live.

**`--- messages ---`** — raw traffic counts.

| Field | Meaning |
|---|---|
| `new_order_attempts` | How many times you called `ctx.submit()`. |
| `denied` | How many never left the building (local gates). |
| `submitted_to_venue` | How many actually reached the venue. `attempts - denied`. |
| `cancel_requests` | How many times you called `ctx.cancel()`. |
| `modify_requests` | How many times you called `ctx.modify()`. |
| `market_events_applied` | How many decoded market messages the simulator processed. This is the size of the day, not something you control — 466 million in this run. |

**`--- terminal state counts ---`** — where your orders ended up.

| Field | Meaning |
|---|---|
| `denied` | Blocked by our own gates. Should be 0 in a well-behaved strategy; a non-zero count means you are computing bad prices or sizes. |
| `rejected` | Refused by the venue. |
| `filled` | Fully filled. |
| `canceled` | Cancelled — by you, or as an IOC remainder. |
| `expired` | Expired. Always 0 today (no expiry mechanism is wired up). |

These are **terminal** counts, so they will not sum to `new_order_attempts` if
some orders were still resting when the run ended.

**`--- markout ---`** — adverse selection.

| Field | Meaning |
|---|---|
| `horizon_ns` | The measurement horizon: `1000000` = 1 ms, `5000000` = 5 ms after each fill. |
| `observations` | How many fills had enough subsequent data to measure. `0` means no fill had a later reference price — common in short runs. |
| `mean_raw_price_units` | Average price move after your fills, **in wire units** (divide by 100,000,000 for rupees), signed in your favour. |

A **negative** markout means the price consistently moved against you right
after you traded — you are being picked off. A **positive** markout means you
were on the right side of the very next move. For a passive strategy, markout
is the single most diagnostic number in this report.

---

## 16. Rules, limits, and gotchas

A checklist of everything that will bite you. Most of these are stated
elsewhere in this document; they are collected here so you can scan them.

### 16.1 Orders are only allowed from `on_book`, `on_market_event`, `on_book_all_message`, and `on_trade`

From `on_fill`, `on_order_update`, or `on_stop` you get
`Err(CtxError::SubmitNotAllowedHere)` and nothing happens. Set a flag, act on
the next book update. See §6.4.

### 16.2 `submit` takes `Lots`, `modify` takes `Qty`

```rust
ctx.submit(inst, side, order_type, Lots(3))?;                   // 3 lots
ctx.modify(ticket, Qty::from_raw(3 * qtrade::RAW_QTY_PER_LOT), None)?;    // also 3 lots
```

`Qty::from_raw(3)` is **not** three lots. It is 3/10000ths of a lot. See §7.

### 16.3 Prices must be exact multiples of `tick_size`

Otherwise the order is denied with `DenyReason::TickSize` before it leaves.
Derive prices from book prices (already on-grid), never from floats. See §7.3.

### 16.4 Order latency is real

With `order_outbound_latency_ns` / `order_inbound_latency_ns` set, the venue
does not see your order the instant you call `submit()`, and you do not learn
the outcome the instant the venue decides. In between, **the market keeps
moving.** An order you sent against a price you saw may arrive to find that
price gone.

`ctx.submit()` still returns `Ok(ticket)` immediately — that is your local id
being issued, not an acceptance. The real outcome arrives later, via
`on_order_update`.

**Every message from the venue takes the inbound leg, whatever caused it**
(2026-10-13). That includes passive fills: if a real trade or a real order
fills your resting order at venue time *t*, `on_fill` sees it at
*t* + `order_inbound_latency_ns`, exactly like the answer to one of your own
messages. So with 250 µs each way:

| Venue time | What happened there | What you see, and when |
|---|---|---|
| `T` | you call `submit()` | `Submitted` (your own state, instantly) |
| `T` + 250 µs | the order arrives and rests | `Accepted` at `T` + 500 µs |
| any later `t` | a real order crosses it | `Filled` (passive) at `t` + 250 µs |

Messages reach you in the order the venue produced them, so a passive fill
can never arrive before the `Accepted` of the order it filled. Before
2026-10-13, passive fills skipped the inbound leg: they reached you 250 µs
early, and right after your order arrived they could even overtake its
`Accepted` (you saw `Submitted → Filled → Accepted`). Results from strategies
that react to passive fills shift slightly after this fix.

### 16.5 The book you see is deliberately stale

`ctx.book()` runs on the capture clock; the simulated exchange's book runs on
the exchange clock, which is ahead. You cannot see the future, by design. See
§0.

### 16.6 `max_single_order_qty` is small and real

For NATURALGAS it was 48 lots on a recent day, not a large round number. It is
a per-instrument, per-day constant from MCX's contract file and does not change
during the session. Read it with
`ctx.refdata().get(id).unwrap().max_single_order_qty` and slice bigger orders
yourself. See §5.3.

### 16.7 Always check `BookState` before trading

`Uninit` and `Recovering` books are not trustworthy. Guard every decision:

```rust
if book.state() != BookState::Ok { return; }
```

### 16.8 Handle empty book sides

`best_bid()` and `best_ask()` return `Option`. Early in the session, or in a
thin contract, one or both can be `None`.

### 16.9 One order can produce many fills

An aggressive order can fill in several pieces, and a resting remainder can then fill passively, in one piece or several (§9.3). Accumulate. Never assume one `on_fill` completes an order. Check
`ctx.order(ticket.id()).leaves_qty` to know what is still working.

### 16.10 `on_book` is a hot path

It fires hundreds of millions of times in a full day. Return early. Do not log
unconditionally. Do not allocate per call.

### 16.11 `depth(n)` has an ambiguous split

It returns up to `n` bids then up to `n` asks in one flat `Vec` with no marker
between them, and either side may be shorter than `n`. Use
`best_bid()`/`best_ask()`/`qty_at_price()` when correctness matters. See §5.1.

### 16.12 `ctx.now()` returns 0 in `on_stop`

There is no current event once the run is over.

### 16.12a `packet_transact_time_ns` is not the exchange's TransactTime

Despite the parameter name in `on_book`/`on_trade`, it carries the **recorder**
timestamp and is identical to `ctx.now()`. For a trade's real exchange send
time, use `trade.event_time`. See §3.2.

### 16.13 You cannot flatten in `on_stop`

Orders are not allowed there. If you want to be flat at end of day, place the
closing order from an `on_book` callback while data is still flowing.

### 16.14 Never write to `/mnt/`

The recording drive is read-only. `report_dir` must be inside your own
workspace.

### 16.15 `Ok(ticket)` from `submit` is not acceptance

It means an id was issued. The order may be denied a moment later. `submit`
returns `Err` only for the `can_submit` violation in §16.1.

### 16.16 Gross P&L is not net P&L

Costs on MCX are large and charged on notional. Read `net_pnl`. See §15.4.

### 16.17 `run_backtest` takes your already-constructed strategy, nothing else

`qtrade::run_backtest(config_path, strategy: S)` — that's the whole call.
Instrument selection is not a parameter any more; it happens inside your own
`on_start` (§4). The `UNDERLYINGS` constant + `new()` pattern you'll see in
every strategy in this tree is just a convention for keeping a strategy and
its own instrument list together, not something `run_backtest` reads. See
§12.1.

### 16.18 Orders on CME or DGCX are denied

Both are read-only pricing venues. An order on one returns `Ok(ticket)` and is
then `Denied` with `DenyReason::ReadOnlyVenue`. See §4.6.

### 16.19 Prices are not comparable across venues

MCX is rupees at `1e8`, CME is dollars at `100`, DGCX DINR is cents per 100 INR
at `100`. Convert before you compare. See §7.5.

### 16.20 `cancel` and `modify` in the wrong state do nothing, and still return `Ok(())`

`cancel` acts only on an open order; `modify` only on `Accepted` or
`PartiallyFilled`. Anywhere else — most often while the order is still
`Submitted` — nothing is sent, no `on_order_update` arrives, and you get
`Ok(())` back. The call is still counted in `report.txt`'s cancel/modify
request counts. Track your orders' state yourself and act only when the call
will do something. See §6.2, §6.3, §9.4.

---

## 17. What does *not* exist yet

Stated plainly, so you do not build on sand.

### 17.1 Four trait methods are dead

`on_warmup_complete`, `on_timer`, `on_session_change`, and
`on_book_state_change` compile, but **nothing in qtrade calls them.** There is
no timer facility, no warmup lifecycle, no session-phase tracking, and no
book-state-change notification. Code you put in them never runs.

If you need time-based behaviour, check `ctx.now()` inside `on_book` — that is
what every existing strategy does.

### 17.2 Only `mode = "backtest"` and `"research"` work

Both replay recorded captures (`research` adds debug tooling, §13.8).
There is no live feed source and no real exchange gateway in this codebase.
Any other `mode` value exits with an error at startup.

The architecture is deliberately built so the *same compiled strategy* will
run live when those two edges exist — you would not rewrite your strategy —
but that day has not arrived.

### 17.3 One strategy per `run_backtest` call

No runtime strategy loader, no multi-strategy config — `run_backtest` is
generic over exactly one `impl Strategy` per call. Nothing stops your own
crate from having several binaries/examples, each running a different
strategy. See §12.3.

(The underlying dispatch machinery *can* route to more than one strategy
correctly as of 2026-09-25 — real per-strategy accounting, fills/order
updates delivered only to their owner, not broadcast — but nothing wires
more than one strategy into a single `run_backtest` call yet. This is an
internal detail, not something you write against today.)

### 17.4 No firm-level view from a strategy

`ctx.position()` and `ctx.pnl()` are always *your* strategy's own. There is no
`ctx.firm_position()` / `ctx.firm_pnl()`.

### 17.5 Only four order types

`LimitDay`, `BookOrCancel`, `Ioc`, `MarketToLimit`. No stop orders, no
icebergs, no GTC/GTD, no auction orders.

### 17.6 No order expiry

`OrderState::Expired` exists in the enum and will always be `0` in
`report.txt`. Nothing wires up GTD or end-of-day expiry.

### 17.7 The simulator does not model your market impact

Your aggressive fills consume liquidity from the replayed book for **your**
accounting, but they do not change what the rest of the market subsequently
does. The recording is a fixed script; nobody in it reacts to you. This is a
documented approximation and it is fine for modest size, but a strategy that
would genuinely have moved the market will look better in backtest than it
would live.

### 17.10 No trading on CME or DGCX, and no cross-venue price conversion

Only MCX is an order venue. CME and DGCX are read-only signals, and there is no
helper for converting between venues' price scales or currencies (§7.5).

### 17.9 `venue_order_id` is informational

It is exposed on `Order` and printed in `events.log`, but you never need it —
every API call takes the `client_order_id`.

---

## Appendix A — one-page cheat sheet

### The imports you will need

```rust
use qtrade::logging;
use qtrade::{Book, BookChangeCause, BookState, Ctx, Depth, FillRecord, InstrumentId, Lots, OrderEventRecord, OrderType, Price, Qty, Side, StartCtx, Strategy, Trade, RAW_QTY_PER_LOT};
// only if you're matching BookChangeCause's variants directly -- see §3.2a
use qtrade::{OrderAdd, OrderDelete, OrderMassDelete, OrderModify, OrderModifySamePriority};
// only if you're querying beyond a plain resolve() -- see §4.3
use qtrade::{Date, Exercise, PricingModel, Right, Settlement, Venue};   // Venue::{MCX, CME, DGCX} -- see §4.6
```

### The trait

| Method | Called? | Orders allowed? |
|---|---|---|
| `on_start(&mut self, ctx: &mut StartCtx)` | once, before data | no |
| `on_book(&mut self, ctx, instrument, seq, packet_ts)` | constantly | **yes** |
| `on_market_event(&mut self, ctx, instrument, BookChangeCause, seq, packet_ts)` | same condition as `on_book` | **yes** |
| `on_book_all_message(&mut self, ctx, instrument, BookChangeCause, seq, packet_ts)` | every book-structural message, undeduped | **yes** |
| `on_trade(&mut self, ctx, instrument, &Trade, seq, packet_ts)` | on every tape print | **yes** |
| `on_fill(&mut self, ctx, &FillRecord)` | on each of your fills | no |
| `on_order_update(&mut self, ctx, &OrderEventRecord)` | on each state change | no |
| `on_stop(&mut self, ctx)` | once, at the end | no |
| `on_warmup_complete` / `on_timer` / `on_session_change` / `on_book_state_change` | **never** | — |

### `StartCtx`

```rust
ctx.resolve("NATURALGAS")                  // -> InstrumentId (this day's front month) -- PANICS if not real (§4.1)
ctx.instruments()                          // -> InstrumentQuery -- .underlying/.kind_is_option/.right/.strike/.expiry/.front_n_expiries
                                            //    .collect() -> Vec<InstrumentId> (zero ok)  |  .one() -> InstrumentId (PANICS unless exactly 1)
ctx.subscribe(id, Depth::Bbo)              // or Depth::Top(5)
```

### `Ctx` reads

```rust
ctx.book(id)                               // -> Option<&dyn Book>
ctx.refdata().get(id)                      // -> Option<&Instrument>  (tick_size, max_single_order_qty, ...)
ctx.now()                                  // -> u64 ns since epoch (0 in on_stop)
ctx.order(client_order_id: ClientOrderId)  // -> Option<&Order> -- from a ticket, use ticket.id()
ctx.position(id)                           // -> i64 LOTS, signed
ctx.pnl()                                  // -> Pnl { gross, net } in rupees
ctx.cost(id, Lots(n), price, side)         // -> Option<Cost>
```

### `Book`

```rust
book.best_bid()                            // -> Option<PriceLevel { price, qty, order_count }>
book.best_ask()
book.depth(n)                              // -> Vec<PriceLevel>: n bids then n asks, ambiguous split
book.qty_at_price(side, price)             // -> Qty
book.state()                               // -> BookState { Uninit, Recovering, Ok, Stale }
```

### `Ctx` writes (only from `on_book` / `on_trade`)

```rust
let ticket = ctx.submit(inst, Side::Buy, OrderType::LimitDay(px), Lots(1))?;  // -> OrderTicket
ctx.cancel(ticket)?;
ctx.modify(ticket, Qty::from_raw(2 * RAW_QTY_PER_LOT), Some(new_px))?;   // Qty is RAW, not lots
```

### Order types

```rust
OrderType::LimitDay(px)       // normal resting limit; fills what it can, rests the rest
OrderType::BookOrCancel(px)   // post-only; venue REJECTS it if it would cross
OrderType::Ioc(px)            // fills now, cancels the remainder instantly
OrderType::MarketToLimit      // sweeps, rests the residual at the last traded price
```

### Units

```rust
WIRE_PRICE_PER_RUPEE = 100_000_000     // rupees  = price.raw() / 100_000_000
RAW_QTY_PER_LOT      =      10_000     // lots    = qty.0   /      10_000
```

### The defensive preamble every callback should start with

```rust
if self.instrument != Some(instrument) { return; }
let now_ns = ctx.now();
let Some(book) = ctx.book(instrument) else { return };
if book.state() != BookState::Ok { return; }
let (Some(bid), Some(ask)) = (book.best_bid(), book.best_ask()) else { return };
let tick = ctx.refdata().get(instrument).map(|i| i.tick_size.raw()).unwrap_or(0);
if tick <= 0 { return; }
```

### Running it (your own crate, `qtrade` in `[dependencies]`)

```rust
mod <name>;
use <name>::<Struct>;

fn main() -> std::process::ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let Some(config_path) = args.get(1) else { return std::process::ExitCode::FAILURE };
    match qtrade::run_backtest(std::path::Path::new(config_path), <Struct>::new()) {
        Ok(_) => std::process::ExitCode::SUCCESS,
        Err(e) => { eprintln!("{e}"); std::process::ExitCode::FAILURE }
    }
}
```

### Run

```bash
cargo build --release
./target/release/<your-binary-name> configs/<your_config>.toml
cat "logs/qtrade/$(ls -t logs/qtrade | head -1)/report.txt"
```

### Output files

```
logs/qtrade/<YYYYMMDD_HHMMSS>/
├── events.log       everything, interleaved, timestamp-ordered
├── orders.csv       every order-state transition
├── fills.csv        every fill
├── tax_report.csv   every fill's cost, broken into 6 components (plain CSV)
└── report.txt       P&L, inventory, OTR, message counts, terminal states, markouts
```

---

## Where to go next

The items below live **inside the qtrade repo itself** — clone it to read
them; you do not need it cloned to build against `qtrade` as a dependency
(§2), only to browse its own source and internal docs.

- **`qtrade/src/strategy/order_lifecycle_demo/`** — a scripted walk through
  every order state, and the strategy compiled into the shipped `qtrade` demo
  binary. The best reference for "what does this callback actually receive".
- **`qtrade/src/strategy/instrument_selection_demo/`** — the §4/Quickstart
  pattern as a real, runnable strategy: define + filter + subscribe a Future
  and a specific Option, place a couple of real trades, stop.
- **`qtrade/src/strategy/mixed_instruments_demo/`** — a pure existence proof
  (subscribes only, never trades) that `ctx.instruments()` really does
  resolve every real kind — commodity and index, Future and Option — in one
  strategy; prints each one's real `settlement`/`pricing_model` back out.
- **`qtrade/src/strategy/dgcx_interleave_demo/`** — reads MCX and DGCX (DINR)
  side by side and checks the two feeds are merged by time; the reference for
  §4.6. `cme_mcx_pricing_demo/` does the same for MCX and CME.
- **`qtrade/src/strategy/three_venue_book_logger/`** — the shortest example of
  reading **all three venues** (MCX, CME, DGCX) at once with `Depth::Top(3)`, using
  `depth_split(3)` to read the bid and ask levels separately.
- **`qtrade/src/strategy/multi_instrument_bracket/`** — a real two-instrument
  strategy with resting orders, `modify()` and `cancel()`.
- **`qtrade/src/strategy/limit_order_book_generator/`** — the simplest possible
  strategy: subscribes and observes, submits nothing.
- **`qtrade/src/strategy/strategy.rs`** — the trait, `Ctx` and `StartCtx`
  themselves, with extensive comments explaining *why* each decision was made.
- **`qtrade/src/lib.rs`** — the library crate itself: `run_backtest`, and the
  header comment explaining exactly what's public and why.
- **`qtrade/src/strategy/README.md`** — the folder convention and its history.
- **`qtrade/src/execution/execution_user_doc.md`** — the order lifecycle in
  depth.
- **`docs/design/ARCHITECTURE.md`** and **`docs/design/ARCHITECTURE-DECISIONS.md`** — the system design
  and the numbered decisions behind it.
