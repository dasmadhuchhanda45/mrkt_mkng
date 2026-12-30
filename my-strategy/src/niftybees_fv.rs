//! NIFTYBEES fair-value market maker (NSE CM), priced off NIFTY futures (NSE FO).
//!
//! Idea (my-strategy/docs/niftybees_fv.md has the full write-up):
//! - NIFTY futures lead; NIFTYBEES follows. Fair value FV = k * F_mid, where k is a
//!   slow, time-based EWMA of ETF_mid / F_mid (it absorbs basis, carry, tracking error).
//! - A one-tick ETF spread (about 0.35 bps) cannot pay an intraday round trip
//!   (about 3.5 bps, mostly STT), so quotes rest away from the touch:
//!       bid = FV - skew - (round_trip_cost/2 + edge),  ask = FV - skew + (round_trip_cost/2 + edge)
//!   They fill when someone sweeps the book; every fill is then priced at least
//!   cost/2 + edge better than FV. Round-trip cost comes from qtrade's own cost model.
//! - Quotes are re-pegged on every futures move: at once when FV moves against a
//!   resting quote, after `requote_ticks` when it moves in its favour.
//! - Inventory skew: skew_ticks = K * Q_ETF (K = `inventory_skew_ticks_per_unit`),
//!   reservation r = FV - skew_ticks * tick. Long pushes both quotes down, short pushes them up.
//! - NIFTY futures are read for fair value only: no futures order is ever placed.
//! - Flatten the ETF from `flatten_at`; halt and flatten on the daily loss limit.
//!
//! One callback drives orders: `on_book` (for both instruments; only the ETF is traded).

use qtrade::logging;
use qtrade::{BookState, Ctx, Depth, FillRecord, InstrumentId, Lots, OrderEventRecord, OrderState, OrderTicket,
             OrderType, ParamSpec, Params, Price, Qty, RAW_QTY_PER_LOT, Side, StartCtx, Strategy, Venue};

const COMPONENT: &str = "NiftyBeesFv";
const ETF_SYMBOL: &str = "NIFTYBEES";
const ETF_SERIES: &str = "EQ";
const FUT_UNDERLYING: &str = "NIFTY";
const RUPEE_RAW: f64 = 100_000_000.0; // display only
const NS_PER_S: u64 = 1_000_000_000;
const IST_OFFSET_NS: u64 = (5 * 3600 + 30 * 60) * NS_PER_S;
const DAY_NS: u64 = 86_400 * NS_PER_S;
/// Ratio samples are taken at most this often (the EWMA is time-based, so this only bounds work).
const RATIO_SAMPLE_NS: u64 = 100_000_000;
/// After a Denied / Rejected quote, wait this long before that side quotes again.
const QUOTE_BACKOFF_NS: u64 = NS_PER_S;
/// Minimum gap between flatten orders on one leg.
const FLATTEN_GAP_NS: u64 = 200_000_000;
/// Recompute the per-unit round-trip cost this often.
const COST_REFRESH_NS: u64 = 60 * NS_PER_S;

fn ist_tod(utc_ns: u64) -> u64 { (utc_ns + IST_OFFSET_NS) % DAY_NS }
fn rs(raw: i64) -> f64 { raw as f64 / RUPEE_RAW }

fn parse_hms(name: &str, s: &str) -> Result<u64, String> {
    let p: Vec<&str> = s.split(':').collect();
    let bad = || format!("{name}: expected \"HH:MM:SS\", got {s:?}");
    if p.len() != 3 { return Err(bad()); }
    let h: u64 = p[0].parse().map_err(|_| bad())?;
    let m: u64 = p[1].parse().map_err(|_| bad())?;
    let sec: u64 = p[2].parse().map_err(|_| bad())?;
    if h > 23 || m > 59 || sec > 59 { return Err(bad()); }
    Ok((h * 3600 + m * 60 + sec) * NS_PER_S)
}

// ── parameters ───────────────────────────────────────────────────────────────

#[derive(Clone, Debug, Default)]
struct Cfg {
    quote_size_units: i64,
    max_etf_units: i64,
    edge_ticks: i64,
    requote_ticks: i64,
    ratio_halflife_secs: f64,
    ratio_max_spread_ticks: i64,
    warmup_secs: u64,
    inventory_skew_ticks_per_unit: f64,
    max_fv_gap_ticks: i64,
    refill_delay_ms: u64,
    trade_from: u64,
    flatten_at: u64,
    daily_loss_limit_rupees: f64,
}

// ── order tracking ───────────────────────────────────────────────────────────

#[derive(Clone, Copy, Debug)]
struct Tracked {
    ticket: OrderTicket,
    state: OrderState,
    price_raw: i64,
    qty_lots: i64,
}

impl Tracked {
    fn new(ticket: OrderTicket, price_raw: i64, qty_lots: i64) -> Self {
        Tracked { ticket, state: OrderState::Submitted, price_raw, qty_lots }
    }
    fn modifiable(&self) -> bool { matches!(self.state, OrderState::Accepted | OrderState::PartiallyFilled) }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Stage {
    /// Collecting ETF/futures ratio samples; no orders.
    Warmup,
    /// Quoting the ETF around FV.
    Quoting,
    /// Cancelling quotes and closing the ETF position (time or loss limit).
    Flatten,
    /// Flat after Flatten; nothing more to do.
    Done,
}

#[derive(Default)]
struct Stats {
    etf_fills: u64,
    etf_units_bought: i64,
    etf_units_sold: i64,
    quote_submits: u64,
    quote_modifies: u64,
    denied: u64,
}

pub struct NiftyBeesFv {
    cfg: Cfg,
    etf: Option<InstrumentId>,
    fut: Option<InstrumentId>,
    stage: Stage,
    // refdata, read on the first book update
    etf_tick: i64,
    // market state
    fut_mid: f64, // wire units; NIFTY futures are read for FV only
    etf_bid: i64,
    etf_ask: i64,
    // fair value
    k: f64,
    k_t: u64,
    first_sample_t: u64,
    ratio_n: u64,
    fv_gap_blocked: bool,
    // costs
    half_cost_raw: f64, // round-trip cost per ETF unit / 2, wire units
    cost_t: u64,
    // ETF position in units and cash in rupees
    etf_pos: i64,
    cash_rs: f64,
    // orders
    bid: Option<Tracked>,
    ask: Option<Tracked>,
    etf_exit: Option<Tracked>,
    bid_backoff_until: u64,
    ask_backoff_until: u64,
    last_etf_exit_t: u64,
    halted: bool,
    stats: Stats,
}

/// `src/main.rs` builds the strategy as `MyStrategy::new()`.
pub type MyStrategy = NiftyBeesFv;

impl Default for NiftyBeesFv {
    fn default() -> Self { Self::new() }
}

impl NiftyBeesFv {
    pub fn new() -> Self {
        NiftyBeesFv {
            cfg: Cfg::default(), etf: None, fut: None, stage: Stage::Warmup,
            etf_tick: 0,
            fut_mid: 0.0, etf_bid: 0, etf_ask: 0,
            k: 0.0, k_t: 0, first_sample_t: 0, ratio_n: 0, fv_gap_blocked: false, half_cost_raw: 0.0, cost_t: 0,
            etf_pos: 0, cash_rs: 0.0,
            bid: None, ask: None, etf_exit: None,
            bid_backoff_until: 0, ask_backoff_until: 0, last_etf_exit_t: 0,
            halted: false, stats: Stats::default(),
        }
    }

    fn log(&self, now: u64, tag: &str, detail: &str) {
        tracing::info!("{}", logging::line(COMPONENT, Some(now), tag, detail));
    }

    fn set_stage(&mut self, now: u64, s: Stage, why: &str) {
        if self.stage != s {
            self.log(now, "STAGE", &format!("{:?} -> {:?}: {why}", self.stage, s));
            self.stage = s;
        }
    }

    fn fv(&self) -> f64 { self.k * self.fut_mid }

    /// Inventory skew in ticks for an ETF position: K * Q_ETF.
    fn skew_ticks(&self, q_etf: i64) -> f64 { self.cfg.inventory_skew_ticks_per_unit * q_etf as f64 }

    fn mtm_net_rs(&self, ctx: &Ctx) -> f64 {
        let etf_mid = (self.etf_bid + self.etf_ask) as f64 / 2.0;
        let pnl = ctx.pnl();
        self.cash_rs + self.etf_pos as f64 * etf_mid / RUPEE_RAW - (pnl.gross - pnl.net)
    }

    fn read_refdata(&mut self, ctx: &Ctx) -> bool {
        if self.etf_tick > 0 { return true; }
        let Some(e) = self.etf else { return false };
        let Some(ei) = ctx.refdata().get(e) else { return false };
        let et = ei.tick_size.raw() as i64;
        if et <= 0 {
            self.log(ctx.now(), "REFDATA-BAD", &format!("etf tick {et}; not trading"));
            return false;
        }
        self.etf_tick = et;
        self.log(ctx.now(), "REFDATA", &format!("ETF tick Rs{:.2}", rs(et)));
        true
    }

    fn refresh_cost(&mut self, ctx: &Ctx, now: u64) {
        if self.cost_t != 0 && now < self.cost_t + COST_REFRESH_NS { return; }
        let Some(etf) = self.etf else { return };
        let q = self.cfg.quote_size_units.max(1);
        let px = Price::inr((self.etf_bid + self.etf_ask) / 2 / self.etf_tick * self.etf_tick);
        let (Some(b), Some(s)) = (ctx.cost(etf, Lots(q), px, Side::Buy), ctx.cost(etf, Lots(q), px, Side::Sell)) else { return };
        let per_unit_rs = (b.total_rupees + s.total_rupees) / q as f64;
        let first = self.cost_t == 0;
        self.half_cost_raw = per_unit_rs / 2.0 * RUPEE_RAW;
        self.cost_t = now;
        if first {
            self.log(now, "COST", &format!("ETF round trip Rs{per_unit_rs:.4}/unit ({:.2} bps) -> half-spread floor {:.1} ticks",
                per_unit_rs / rs(px.raw() as i64) * 1e4, self.half_cost_raw / self.etf_tick as f64));
        }
    }

    fn update_ratio(&mut self, now: u64) {
        if self.fut_mid <= 0.0 || self.etf_bid <= 0 { return; }
        if self.etf_ask - self.etf_bid > self.cfg.ratio_max_spread_ticks * self.etf_tick { return; }
        if self.k_t != 0 && now < self.k_t + RATIO_SAMPLE_NS { return; }
        let r = (self.etf_bid + self.etf_ask) as f64 / 2.0 / self.fut_mid;
        if self.k_t == 0 {
            self.k = r;
            self.ratio_n = 1;
            self.first_sample_t = now;
            self.log(now, "RATIO-INIT", &format!("k={r:.8}"));
        } else if self.stage == Stage::Warmup {
            // equal weight over the warm-up, so one stale opening book can't anchor FV
            self.ratio_n += 1;
            self.k += (r - self.k) / self.ratio_n as f64;
        } else {
            let tau = self.cfg.ratio_halflife_secs / std::f64::consts::LN_2 * 1e9;
            let a = 1.0 - (-((now - self.k_t) as f64) / tau).exp();
            self.k += a * (r - self.k);
        }
        self.k_t = now;
    }

    /// (bid, ask) prices in wire units, on the tick grid and passive against the current ETF book.
    fn desired_quotes(&self) -> (i64, i64) {
        let t = self.etf_tick as f64;
        let r = self.fv() - self.skew_ticks(self.etf_pos) * t;
        let half = self.half_cost_raw + (self.cfg.edge_ticks * self.etf_tick) as f64;
        let bid = ((r - half) / t).floor() as i64 * self.etf_tick;
        let ask = ((r + half) / t).ceil() as i64 * self.etf_tick;
        (bid.min(self.etf_ask - self.etf_tick), ask.max(self.etf_bid + self.etf_tick))
    }

    fn is_open(ctx: &Ctx, t: &Option<Tracked>) -> bool {
        t.is_some_and(|o| ctx.order(o.ticket.id()).is_some_and(|ord| !ord.state.is_terminal()))
    }

    /// Cancel only an order resting at the venue; anything in flight is left to finish.
    fn cancel_if_resting(&self, ctx: &mut Ctx, t: &Option<Tracked>, now: u64, why: &str) {
        let Some(o) = t else { return };
        if !o.modifiable() { return; }
        match ctx.cancel(o.ticket) {
            Ok(()) => self.log(now, "CANCEL", &format!("{:?} @ Rs{:.2}: {why}", o.ticket.id(), rs(o.price_raw))),
            Err(e) => self.log(now, "CANCEL-ERR", &format!("{:?}: {e:?}", o.ticket.id())),
        }
    }

    /// Keep one passive ETF quote on `side` at `px` for `qty` units.
    fn manage_quote(&mut self, ctx: &mut Ctx, now: u64, side: Side, px: i64, qty: i64) {
        let etf = self.etf.unwrap();
        let slot = if side == Side::Buy { self.bid } else { self.ask };
        let backoff = if side == Side::Buy { self.bid_backoff_until } else { self.ask_backoff_until };
        match slot {
            None => {
                if qty <= 0 || now < backoff { return; }
                match ctx.submit(etf, side, OrderType::LimitDay(Price::inr(px)), Lots(qty)) {
                    Ok(ticket) => {
                        self.stats.quote_submits += 1;
                        self.log(now, "QUOTE", &format!("{side:?} {qty} @ Rs{:.2} | FV Rs{:.4} etf_pos {} skew {:+.2} ticks book {:.2}/{:.2}",
                            rs(px), self.fv() / RUPEE_RAW, self.etf_pos, self.skew_ticks(self.etf_pos), rs(self.etf_bid), rs(self.etf_ask)));
                        let t = Some(Tracked::new(ticket, px, qty));
                        if side == Side::Buy { self.bid = t } else { self.ask = t }
                    }
                    Err(e) => self.log(now, "QUOTE-ERR", &format!("{side:?} {qty} @ Rs{:.2}: {e:?}", rs(px))),
                }
            }
            Some(o) => {
                if qty <= 0 {
                    self.cancel_if_resting(ctx, &slot, now, "inventory limit");
                    return;
                }
                if !o.modifiable() { return; } // in flight: wait for the venue's answer
                // Against us (bid above desired / ask below desired): re-peg at once.
                // In our favour: only after requote_ticks, to limit order traffic.
                let diff = if side == Side::Buy { o.price_raw - px } else { px - o.price_raw };
                let need = diff >= self.etf_tick || -diff >= self.cfg.requote_ticks * self.etf_tick || o.qty_lots != qty;
                if !need { return; }
                match ctx.modify(o.ticket, Qty::from_raw(qty * RAW_QTY_PER_LOT as i64), Some(Price::inr(px))) {
                    Ok(()) => {
                        self.stats.quote_modifies += 1;
                        self.log(now, "REQUOTE", &format!("{side:?} {:?} {} @ Rs{:.2} -> {} @ Rs{:.2} | FV Rs{:.4}",
                            o.ticket.id(), o.qty_lots, rs(o.price_raw), qty, rs(px), self.fv() / RUPEE_RAW));
                        let n = Tracked { state: OrderState::PendingUpdate, price_raw: px, qty_lots: qty, ..o };
                        if side == Side::Buy { self.bid = Some(n) } else { self.ask = Some(n) }
                    }
                    Err(e) => self.log(now, "REQUOTE-ERR", &format!("{:?}: {e:?}", o.ticket.id())),
                }
            }
        }
    }

    fn flatten(&mut self, ctx: &mut Ctx, now: u64) {
        // 1. quotes away first; a late fill changes the position we close.
        let (b, a) = (self.bid, self.ask);
        self.cancel_if_resting(ctx, &b, now, "flatten");
        self.cancel_if_resting(ctx, &a, now, "flatten");
        if Self::is_open(ctx, &self.bid) || Self::is_open(ctx, &self.ask) { return; }
        // 2. ETF: Ioc at the touch for the whole position (partial fills: retried next time).
        if self.etf_pos != 0 && !Self::is_open(ctx, &self.etf_exit) && now >= self.last_etf_exit_t + FLATTEN_GAP_NS {
            let (side, px) = if self.etf_pos > 0 { (Side::Sell, self.etf_bid) } else { (Side::Buy, self.etf_ask) };
            let q = self.etf_pos.abs();
            self.last_etf_exit_t = now;
            match ctx.submit(self.etf.unwrap(), side, OrderType::Ioc(Price::inr(px)), Lots(q)) {
                Ok(ticket) => {
                    self.log(now, "FLATTEN-ETF", &format!("{side:?} {q} Ioc @ Rs{:.2}", rs(px)));
                    self.etf_exit = Some(Tracked::new(ticket, px, q));
                }
                Err(e) => self.log(now, "FLATTEN-ETF-ERR", &format!("{e:?}")),
            }
        }
        if self.etf_pos == 0 && !Self::is_open(ctx, &self.etf_exit) {
            let m = self.mtm_net_rs(ctx);
            self.set_stage(now, Stage::Done, &format!("flat, net MTM Rs{m:.2}"));
        }
    }

    fn on_etf_book(&mut self, ctx: &mut Ctx, now: u64) {
        let tod = ist_tod(now);
        match self.stage {
            Stage::Done => return,
            Stage::Flatten => return self.flatten(ctx, now),
            _ => {}
        }
        if tod >= self.cfg.flatten_at {
            self.set_stage(now, Stage::Flatten, "flatten_at reached");
            return self.flatten(ctx, now);
        }
        if !self.halted && self.stage == Stage::Quoting && self.mtm_net_rs(ctx) < -self.cfg.daily_loss_limit_rupees {
            self.halted = true;
            let m = self.mtm_net_rs(ctx);
            self.set_stage(now, Stage::Flatten, &format!("loss limit: net MTM Rs{m:.2}"));
            return self.flatten(ctx, now);
        }
        if self.stage == Stage::Warmup {
            if self.k_t == 0 || tod < self.cfg.trade_from || now < self.first_sample_t + self.cfg.warmup_secs * NS_PER_S { return; }
            self.set_stage(now, Stage::Quoting, &format!("k={:.8} FV Rs{:.4}", self.k, self.fv() / RUPEE_RAW));
        }
        self.refresh_cost(ctx, now);
        if self.half_cost_raw <= 0.0 { return; }
        let gap_ticks = ((self.etf_bid + self.etf_ask) as f64 / 2.0 - self.fv()) / self.etf_tick as f64;
        // hysteresis: block above the limit, release only below 70% of it
        let lim = self.cfg.max_fv_gap_ticks as f64;
        let blocked = if self.fv_gap_blocked { gap_ticks.abs() > 0.7 * lim } else { gap_ticks.abs() > lim };
        if blocked != self.fv_gap_blocked {
            self.fv_gap_blocked = blocked;
            self.log(now, if blocked { "FV-GAP-ON" } else { "FV-GAP-OFF" }, &format!(
                "ETF mid - FV = {gap_ticks:+.1} ticks (limit {}) | k {:.8} FV Rs{:.4} book {:.2}/{:.2}",
                self.cfg.max_fv_gap_ticks, self.k, self.fv() / RUPEE_RAW, rs(self.etf_bid), rs(self.etf_ask)));
        }
        if blocked {
            let (b, a) = (self.bid, self.ask);
            self.cancel_if_resting(ctx, &b, now, "FV gap");
            self.cancel_if_resting(ctx, &a, now, "FV gap");
            return;
        }
        let (bpx, apx) = self.desired_quotes();
        let max = self.cfg.max_etf_units;
        let bq = self.cfg.quote_size_units.min(max - self.etf_pos);
        let aq = self.cfg.quote_size_units.min(max + self.etf_pos);
        self.manage_quote(ctx, now, Side::Buy, bpx, bq);
        self.manage_quote(ctx, now, Side::Sell, apx, aq);
    }

    fn slot_for(&mut self, id: qtrade::ClientOrderId) -> Option<(&'static str, &mut Option<Tracked>)> {
        for (name, slot) in [("bid", &mut self.bid), ("ask", &mut self.ask), ("etf_exit", &mut self.etf_exit)] {
            if slot.is_some_and(|o| o.ticket.id() == id) { return Some((name, slot)); }
        }
        None
    }
}

impl Strategy for NiftyBeesFv {
    fn declare_params(&self) -> Vec<ParamSpec> {
        vec![
            ParamSpec::new("quote_size_units", "integer, 1 to 50000", "NIFTYBEES units per quote"),
            ParamSpec::new("max_etf_units", "integer, >= quote_size_units", "absolute ETF position limit, units"),
            ParamSpec::new("edge_ticks", "integer, 0 to 100", "ticks added beyond half the round-trip cost on each side"),
            ParamSpec::new("requote_ticks", "integer, 1 to 100", "re-peg a quote that FV moved in its favour only after this many ticks"),
            ParamSpec::new("ratio_halflife_secs", "integer, 10 to 36000", "half-life of the ETF/futures ratio EWMA"),
            ParamSpec::new("ratio_max_spread_ticks", "integer, 1 to 20", "only sample the ratio when the ETF spread is at most this"),
            ParamSpec::new("warmup_secs", "integer, 0 to 3600", "ratio samples before the first quote"),
            ParamSpec::new("inventory_skew_ticks_per_unit", "float, 0 to 1", "K: both quotes shift K * ETF position ticks (long down, short up)"),
            ParamSpec::new("max_fv_gap_ticks", "integer, 1 to 1000", "no quotes while |ETF mid - FV| is above this (FV not trusted)"),
            ParamSpec::new("refill_delay_ms", "integer, 0 to 60000", "after a fill, that side waits this long before quoting again"),
            ParamSpec::new("trade_from", "\"HH:MM:SS\" IST", "first quote no earlier than this"),
            ParamSpec::new("flatten_at", "\"HH:MM:SS\" IST, before session_end", "cancel quotes and close the ETF position from this time"),
            ParamSpec::new("daily_loss_limit_rupees", "integer, > 0", "halt and flatten when net MTM falls below minus this"),
        ]
    }

    fn apply_params(&mut self, p: &Params) -> Result<(), String> {
        let int_in = |n: &str, lo: i64, hi: i64| -> Result<i64, String> {
            let v = p.integer(n)?;
            if v < lo || v > hi { return Err(format!("{n} = {v}: must be {lo} to {hi}")); }
            Ok(v)
        };
        let c = Cfg {
            quote_size_units: int_in("quote_size_units", 1, 50_000)?,
            max_etf_units: int_in("max_etf_units", 1, 1_000_000)?,
            edge_ticks: int_in("edge_ticks", 0, 100)?,
            requote_ticks: int_in("requote_ticks", 1, 100)?,
            ratio_halflife_secs: int_in("ratio_halflife_secs", 10, 36_000)? as f64,
            ratio_max_spread_ticks: int_in("ratio_max_spread_ticks", 1, 20)?,
            warmup_secs: int_in("warmup_secs", 0, 3600)? as u64,
            inventory_skew_ticks_per_unit: p.float("inventory_skew_ticks_per_unit")?,
            max_fv_gap_ticks: int_in("max_fv_gap_ticks", 1, 1000)?,
            refill_delay_ms: int_in("refill_delay_ms", 0, 60_000)? as u64,
            trade_from: parse_hms("trade_from", p.text("trade_from")?)?,
            flatten_at: parse_hms("flatten_at", p.text("flatten_at")?)?,
            daily_loss_limit_rupees: int_in("daily_loss_limit_rupees", 1, 100_000_000)? as f64,
        };
        if c.max_etf_units < c.quote_size_units { return Err("max_etf_units: must be >= quote_size_units".into()); }
        if !(0.0..=1.0).contains(&c.inventory_skew_ticks_per_unit) {
            return Err(format!("inventory_skew_ticks_per_unit = {}: must be 0 to 1", c.inventory_skew_ticks_per_unit));
        }
        if c.flatten_at <= c.trade_from { return Err("flatten_at: must be after trade_from".into()); }
        self.cfg = c;
        Ok(())
    }

    fn on_start(&mut self, ctx: &mut StartCtx) {
        let etf = ctx.instruments().venue(Venue::NSE).underlying(ETF_SYMBOL).kind_is_equity().series(ETF_SERIES).one();
        let fut = ctx.instruments().venue(Venue::NSE).underlying(FUT_UNDERLYING).kind_is_future().front_n_expiries(1).one();
        ctx.subscribe(etf, Depth::Bbo);
        ctx.subscribe(fut, Depth::Bbo);
        self.etf = Some(etf);
        self.fut = Some(fut);
        tracing::info!("{}", logging::line(COMPONENT, None, "SUBSCRIBE",
            &format!("{ETF_SYMBOL} {ETF_SERIES} id={} (traded) | {FUT_UNDERLYING} front future id={} (fair value only, never traded) | {:?}", etf.0, fut.0, self.cfg)));
    }

    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, _seq: u64, _t: u64) {
        let is_etf = Some(instrument) == self.etf;
        if !is_etf && Some(instrument) != self.fut { return; }
        if !self.read_refdata(ctx) { return; }
        let now = ctx.now();
        let Some(book) = ctx.book(instrument) else { return };
        let (b, a) = match (book.best_bid(), book.best_ask()) {
            (Some(b), Some(a)) if book.state() == BookState::Ok && b.price < a.price => (b.price.raw() as i64, a.price.raw() as i64),
            _ => return,
        };
        if is_etf {
            self.etf_bid = b;
            self.etf_ask = a;
        } else {
            self.fut_mid = (b + a) as f64 / 2.0;
        }
        if self.etf_bid <= 0 || self.fut_mid <= 0.0 { return; }
        self.update_ratio(now);
        // Every futures move re-pegs the ETF quotes, so both instruments drive the same decision.
        self.on_etf_book(ctx, now);
    }

    fn on_fill(&mut self, ctx: &mut Ctx, fill: &FillRecord) {
        let lots = (fill.qty.raw() / RAW_QTY_PER_LOT) as i64;
        let sgn = if fill.side == Side::Buy { 1 } else { -1 };
        let px = fill.price.raw() as i64;
        let now = ctx.now();
        if Some(fill.instrument) == self.etf {
            let before = self.etf_pos;
            self.etf_pos += sgn * lots;
            self.cash_rs -= sgn as f64 * lots as f64 * rs(px);
            self.stats.etf_fills += 1;
            if sgn > 0 { self.stats.etf_units_bought += lots } else { self.stats.etf_units_sold += lots }
            let until = now + self.cfg.refill_delay_ms * 1_000_000;
            if self.bid.is_some_and(|o| o.ticket.id() == fill.client_order_id) { self.bid_backoff_until = until; }
            if self.ask.is_some_and(|o| o.ticket.id() == fill.client_order_id) { self.ask_backoff_until = until; }
            let edge_ticks = if self.fv() > 0.0 { sgn as f64 * (self.fv() - px as f64) / self.etf_tick as f64 } else { 0.0 };
            self.log(now, "FILL-ETF", &format!("{:?} {:?} {lots} @ Rs{:.2} | FV Rs{:.4} edge {edge_ticks:+.1} ticks | etf_pos {} (before {before}, skew {:+.2} ticks)",
                fill.client_order_id, fill.side, rs(px), self.fv() / RUPEE_RAW, self.etf_pos, self.skew_ticks(before)));
        } else {
            // The strategy never sends a futures order; a fill here would be a bug.
            self.log(now, "UNEXPECTED-FILL", &format!("{:?} on {:?}: {:?} {lots} @ Rs{:.2}",
                fill.client_order_id, fill.instrument, fill.side, rs(px)));
        }
    }

    fn on_order_update(&mut self, ctx: &mut Ctx, u: &OrderEventRecord) {
        let now = ctx.now();
        let st = u.resulting_state;
        let Some((name, slot)) = self.slot_for(u.client_order_id) else { return };
        let mut o = slot.unwrap();
        o.state = st;
        if let Some(p) = u.order_price { o.price_raw = p.raw() as i64; } // the venue's working price (a refused modify keeps the old one)
        *slot = if st.is_terminal() { None } else { Some(o) };
        if matches!(st, OrderState::Denied | OrderState::Rejected) {
            self.stats.denied += 1;
            match name {
                "bid" => self.bid_backoff_until = now + QUOTE_BACKOFF_NS,
                "ask" => self.ask_backoff_until = now + QUOTE_BACKOFF_NS,
                _ => {}
            }
        }
        self.log(now, "ORDER", &format!("{name} {:?} -> {st:?}: {}", u.client_order_id, u.description));
    }

    fn on_stop(&mut self, ctx: &mut Ctx) {
        let s = &self.stats;
        let pnl = ctx.pnl();
        tracing::info!("{}", logging::line(COMPONENT, None, "SUMMARY", &format!(
            "stage {:?} | ETF fills {} bought {} sold {} | quotes {} requotes {} denied/rejected {} | end etf_pos {} | cash Rs{:.2} gross Rs{:.2} net Rs{:.2}",
            self.stage, s.etf_fills, s.etf_units_bought, s.etf_units_sold,
            s.quote_submits, s.quote_modifies, s.denied, self.etf_pos, self.cash_rs, pnl.gross, pnl.net)));
    }
}
