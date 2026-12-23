//! KineticHawkes Market-Making Strategy for NSE Cash Market
//!
//! Implements: Avellaneda-Stoikov pricing + Hawkes-process intensity
//!             + kinetic queue fill probability model
//!
//! Reference: https://github.com/henryyjiang/kinetichawkes
//! Adapted for Indian market microstructure.

use qtrade::{BookChangeCause, ClientOrderId, Ctx, Depth, FillRecord, InstrumentId, Lots, OrderTicket, OrderType,
             Price, RAW_QTY_PER_LOT, Side, StartCtx, Strategy, Venue};
use tracing::info;

// NSE wire-price constants
const WIRE_PER_RUPEE: f64 = 100_000_000.0;
const WIRE_PER_PAISE: f64 = 1_000_000.0;
// Fallback tick for NSE equities if refdata tick is 0
const DEFAULT_TICK_WIRE: i64 = 5_000_000;   // 5 paise

// ── strategy parameters ───────────────────────────────────────────────────────

struct Params {
    // Avellaneda-Stoikov — all in log-return (fractional) space
    // gamma: dimensionless risk aversion per fractional-price-variance
    // kappa: fill-probability rate (1/fractional_spread); larger = easier fill at tight spreads
    gamma:               f64,
    kappa:               f64,
    // Hawkes (combined — NSE TBT does not deliver aggressor side)
    mu:                  f64,   // baseline intensity (events/ns)
    alpha:               f64,
    beta:                f64,   // decay rate (1/ns)
    // Inventory
    max_inventory:       i64,
    // Session
    t_session_ns:        f64,   // total session duration in ns (~6.25 h NSE continuous)
    // Quote sizing
    order_lots:          i64,
    // Risk
    flat_spread_min_ticks: i64,
    daily_loss_limit_rs:   f64,
}

impl Default for Params {
    fn default() -> Self {
        Self {
            gamma:               0.1,
            // kappa calibrated for NSE equities: P(fill) halves every ~1 tick
            // 1 tick ≈ 5 paise on Rs 1300 stock = 3.85e-4 fractional
            // κ = ln(2) / 3.85e-4 ≈ 1800; use round number
            kappa:               2_000.0,
            mu:                  1e-9,
            alpha:               0.4e-9,
            beta:                2.0e-9,
            max_inventory:       50,
            t_session_ns:        2.25e13,  // 6.25 h
            order_lots:          1,
            flat_spread_min_ticks: 2,
            daily_loss_limit_rs:   5_000.0,
        }
    }
}

// ── Hawkes intensity ──────────────────────────────────────────────────────────

struct HawkesState {
    mu:    f64,
    alpha: f64,
    beta:  f64,
    r:     f64,
    last_t: u64,
}

impl HawkesState {
    fn new(mu: f64, alpha: f64, beta: f64) -> Self {
        Self { mu, alpha, beta, r: 0.0, last_t: 0 }
    }

    fn decay_to(&mut self, t: u64) {
        if self.last_t > 0 && t > self.last_t {
            self.r *= (-self.beta * (t - self.last_t) as f64).exp();
        }
        self.last_t = t;
    }

    fn record_event(&mut self, t: u64) {
        self.decay_to(t);
        self.r += 1.0;
    }

    #[allow(dead_code)]
    fn intensity(&mut self, t: u64) -> f64 {
        self.decay_to(t);
        self.mu + self.alpha * self.r
    }
}

// ── rolling volatility ────────────────────────────────────────────────────────

struct RollingVol {
    window:   usize,
    prices:   Vec<f64>,
    times_ns: Vec<u64>,
}

impl RollingVol {
    fn new(window: usize) -> Self {
        Self {
            window,
            prices: Vec::with_capacity(window + 1),
            times_ns: Vec::with_capacity(window + 1),
        }
    }

    fn push(&mut self, mid_paise: f64, t_ns: u64) {
        self.prices.push(mid_paise);
        self.times_ns.push(t_ns);
        if self.prices.len() > self.window {
            self.prices.remove(0);
            self.times_ns.remove(0);
        }
    }

    // Fractional (log-return) vol per √ns — dimensionless rate
    fn sigma(&self) -> f64 {
        let n = self.prices.len();
        if n < 2 { return 0.0; }
        let t_span = (self.times_ns[n - 1] - self.times_ns[0]) as f64;
        if t_span <= 0.0 { return 0.0; }
        let var_per_ns: f64 = self.prices.windows(2)
            .filter_map(|w| {
                if w[0] > 0.0 && w[1] > 0.0 { Some((w[1] / w[0]).ln().powi(2)) } else { None }
            })
            .sum::<f64>() / t_span;
        var_per_ns.sqrt()
    }
}

// ── open order tracking ───────────────────────────────────────────────────────

struct OpenQuote {
    price_raw: i64,
    ticket:    OrderTicket,
}

// ── main strategy ─────────────────────────────────────────────────────────────

pub struct KineticHawkesStrategy {
    instrument:       Option<InstrumentId>,
    symbol:           &'static str,
    series:           &'static str,
    params:           Params,
    h:                HawkesState,
    vol:              RollingVol,
    inventory_lots:   i64,
    realised_pnl_raw: i64,
    bid_quote:        Option<OpenQuote>,
    ask_quote:        Option<OpenQuote>,
    session_started:  bool,
    session_start_ns: u64,
    halted:           bool,
    squaring_off:     bool,
    squareoff_ticket: Option<OrderTicket>,
}

/// `src/main.rs` builds the strategy as `MyStrategy::new()`.
pub type MyStrategy = KineticHawkesStrategy;

impl KineticHawkesStrategy {
    pub fn new() -> Self {
        let sym_str = std::env::var("STRATEGY_SYMBOL")
            .unwrap_or_else(|_| "RELIANCE".to_string());
        let symbol: &'static str = Box::leak(sym_str.into_boxed_str());
        let p = Params::default();
        let (mu, alpha, beta) = (p.mu, p.alpha, p.beta);
        Self {
            instrument:       None,
            symbol,
            series:           "EQ",
            params:           p,
            h:                HawkesState::new(mu, alpha, beta),
            vol:              RollingVol::new(200),
            inventory_lots:   0,
            realised_pnl_raw: 0,
            bid_quote:        None,
            ask_quote:        None,
            session_started:  false,
            session_start_ns: 0,
            halted:           false,
            squaring_off:     false,
            squareoff_ticket: None,
        }
    }

    fn compute_quotes(&self, mid_raw: i64, t_now: u64, tick_raw: i64) -> (i64, i64) {
        let p = &self.params;

        // sigma() returns fractional log-return vol per √ns (dimensionless rate).
        // Add Hawkes-intensity contribution scaled to fractional space.
        let sigma_frac = self.vol.sigma();
        let mid_paise = mid_raw as f64 / WIRE_PER_PAISE;
        let lambda = p.mu + p.alpha * self.h.r;  // events/ns
        // Convert lambda to fractional-price variance rate: divide by mid² (paise²)
        let lambda_frac = if mid_paise > 1.0 { lambda / (mid_paise * mid_paise) } else { 0.0 };
        // Minimum floor: ~1% daily vol / √(1 day) expressed per √ns
        // 0.01 / √(2.25e13) ≈ 2.1e-9 per √ns
        let sigma_frac_eff = (sigma_frac * sigma_frac + 0.01 * lambda_frac).sqrt()
            .max(2.1e-9_f64);

        let t_elapsed = if self.session_started && t_now > self.session_start_ns {
            (t_now - self.session_start_ns) as f64
        } else {
            0.0
        };
        let t_rem = (p.t_session_ns - t_elapsed).max(1e9);

        let mid_f = mid_raw as f64;
        let inv_f = self.inventory_lots as f64;

        // var_horizon: dimensionless price variance over remaining session
        let var_horizon = sigma_frac_eff * sigma_frac_eff * t_rem;

        // Reservation price in wire-raw (fractional deviation from mid)
        let reservation = mid_f * (1.0 - inv_f * p.gamma * var_horizon);

        // Half-spread: AS formula produces fractional spreads, then scale to wire-raw
        let spread_frac_1 = p.gamma * var_horizon;
        let spread_frac_2 = (2.0 / p.gamma) * (1.0 + p.gamma / p.kappa).ln();
        let half_spread = ((spread_frac_1 + spread_frac_2) / 2.0 * mid_f)
            .max((p.flat_spread_min_ticks * tick_raw) as f64);

        // Inventory skew in wire-raw
        let skew = -inv_f / p.max_inventory as f64 * half_spread * 0.3;

        let bid = ((reservation - half_spread + skew) / tick_raw as f64).round() as i64 * tick_raw;
        let ask = {
            let a = ((reservation + half_spread + skew) / tick_raw as f64).round() as i64 * tick_raw;
            if a <= bid { bid + tick_raw } else { a }
        };
        // Sanity: quotes must be positive and within 10% of mid
        let mid_i = mid_raw;
        let max_dev = mid_i / 10;
        let bid = bid.clamp(mid_i - max_dev, mid_i - tick_raw);
        let ask = ask.clamp(mid_i + tick_raw, mid_i + max_dev);
        // Re-snap to tick: mid is often between ticks, making clamp bounds off-tick.
        let bid = (bid / tick_raw) * tick_raw;
        let ask = ((ask + tick_raw - 1) / tick_raw) * tick_raw;
        (bid, ask)
    }

    fn should_halt(&self) -> bool {
        if self.halted { return true; }
        if self.inventory_lots.abs() >= self.params.max_inventory { return true; }
        let loss_rs = -(self.realised_pnl_raw as f64 / WIRE_PER_RUPEE);
        loss_rs > self.params.daily_loss_limit_rs
    }

    fn ist_hm(utc_ns: u64) -> (u64, u64) {
        const IST_OFFSET_NS: u64 = (5 * 3600 + 30 * 60) * 1_000_000_000;
        let ist_s = (utc_ns + IST_OFFSET_NS) / 1_000_000_000;
        let hour   = (ist_s % 86400) / 3600;
        let minute = (ist_s % 3600)  / 60;
        (hour, minute)
    }

    // NSE continuous trading: 09:15 – 15:30
    fn in_session(t_ns: u64) -> bool {
        let (h, m) = Self::ist_hm(t_ns);
        (h == 9 && m >= 15) || (h >= 10 && h <= 14) || (h == 15 && m < 30)
    }

    // Squareoff window: 15:15 – 15:30
    fn is_squareoff_time(t_ns: u64) -> bool {
        let (h, m) = Self::ist_hm(t_ns);
        h == 15 && m >= 15
    }

    fn order_is_live(&self, ctx: &Ctx, ticket: OrderTicket) -> bool {
        ctx.order(ticket.id()).map_or(false, |o| !o.state.is_terminal())
    }
}

impl Default for KineticHawkesStrategy {
    fn default() -> Self { Self::new() }
}

// ── Strategy trait ────────────────────────────────────────────────────────────

impl Strategy for KineticHawkesStrategy {
    fn on_start(&mut self, ctx: &mut StartCtx) {
        let id = ctx.instruments()
            .venue(Venue::NSE)
            .underlying(self.symbol)
            .kind_is_equity()
            .series(self.series)
            .one();
        ctx.subscribe(id, Depth::Bbo);
        self.instrument = Some(id);
        info!("KineticHawkes: subscribed {} {} id={:?}", self.symbol, self.series, id);
    }

    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId,
               _seq: u64, packet_ts: u64) {
        if self.instrument != Some(instrument) { return; }
        if !Self::in_session(packet_ts) { return; }

        let Some(book) = ctx.book(instrument) else { return };
        let Some(bid_level) = book.best_bid() else { return };
        let Some(ask_level) = book.best_ask() else { return };
        if bid_level.price >= ask_level.price { return; }

        let bid_raw = bid_level.price.raw() as i64;
        let ask_raw = ask_level.price.raw() as i64;
        let mid_raw = (bid_raw + ask_raw) / 2;

        let tick_raw = ctx.refdata()
            .get(instrument)
            .map(|i| i.tick_size.raw() as i64)
            .unwrap_or(DEFAULT_TICK_WIRE)
            .max(DEFAULT_TICK_WIRE);

        if !self.session_started {
            self.session_start_ns = packet_ts;
            self.session_started = true;
        }

        let mid_paise = mid_raw as f64 / WIRE_PER_PAISE;
        self.vol.push(mid_paise, packet_ts);

        // ── end-of-day squareoff (15:15 – 15:30 IST) ────────────────────────────
        if Self::is_squareoff_time(packet_ts) {
            self.squaring_off = true;
        }

        if self.squaring_off {
            // Cancel all resting market-making quotes
            if let Some(bq) = self.bid_quote.take() {
                if self.order_is_live(ctx, bq.ticket) { let _ = ctx.cancel(bq.ticket); }
            }
            if let Some(aq) = self.ask_quote.take() {
                if self.order_is_live(ctx, aq.ticket) { let _ = ctx.cancel(aq.ticket); }
            }
            // Submit aggressive unwind orders 1 lot at a time until flat
            if self.inventory_lots != 0 {
                if let Some(sq) = self.squareoff_ticket {
                    if !self.order_is_live(ctx, sq) {
                        self.squareoff_ticket = None;
                    }
                }
                if self.squareoff_ticket.is_none() {
                    let (side, price_raw) = if self.inventory_lots > 0 {
                        // Long → aggressive sell at best bid
                        (Side::Sell, (bid_raw / tick_raw) * tick_raw)
                    } else {
                        // Short → aggressive buy at best ask
                        (Side::Buy, ((ask_raw + tick_raw - 1) / tick_raw) * tick_raw)
                    };
                    if let Ok(ticket) = ctx.submit(
                        instrument, side,
                        OrderType::LimitDay(Price::inr(price_raw)),
                        Lots(self.params.order_lots),
                    ) {
                        info!("SQUAREOFF {:?} @ {:.4}  inv_before={}",
                            side, price_raw as f64 / WIRE_PER_PAISE, self.inventory_lots);
                        self.squareoff_ticket = Some(ticket);
                    }
                }
            }
            return;
        }

        // ── halt check ──────────────────────────────────────────────────────────
        if self.should_halt() {
            if let Some(bq) = self.bid_quote.take() {
                if self.order_is_live(ctx, bq.ticket) { let _ = ctx.cancel(bq.ticket); }
            }
            if let Some(aq) = self.ask_quote.take() {
                if self.order_is_live(ctx, aq.ticket) { let _ = ctx.cancel(aq.ticket); }
            }
            return;
        }

        let (desired_bid, desired_ask) = self.compute_quotes(mid_raw, packet_ts, tick_raw);

        // ── manage bid ──────────────────────────────────────────────────────────
        if let Some(ref bq) = self.bid_quote {
            if !self.order_is_live(ctx, bq.ticket) {
                self.bid_quote = None;
            } else if (bq.price_raw - desired_bid).abs() >= tick_raw {
                let ticket = bq.ticket;
                let _ = ctx.cancel(ticket);
            }
        }
        if self.bid_quote.is_none() && self.inventory_lots < self.params.max_inventory {
            if let Ok(ticket) = ctx.submit(
                instrument, Side::Buy,
                OrderType::LimitDay(Price::inr(desired_bid)),
                Lots(self.params.order_lots),
            ) {
                self.bid_quote = Some(OpenQuote { price_raw: desired_bid, ticket });
            }
        }

        // ── manage ask ──────────────────────────────────────────────────────────
        if let Some(ref aq) = self.ask_quote {
            if !self.order_is_live(ctx, aq.ticket) {
                self.ask_quote = None;
            } else if (aq.price_raw - desired_ask).abs() >= tick_raw {
                let ticket = aq.ticket;
                let _ = ctx.cancel(ticket);
            }
        }
        if self.ask_quote.is_none() && self.inventory_lots > -self.params.max_inventory {
            if let Ok(ticket) = ctx.submit(
                instrument, Side::Sell,
                OrderType::LimitDay(Price::inr(desired_ask)),
                Lots(self.params.order_lots),
            ) {
                self.ask_quote = Some(OpenQuote { price_raw: desired_ask, ticket });
            }
        }
    }

    fn on_fill(&mut self, _ctx: &mut Ctx, fill: &FillRecord) {
        if self.instrument != Some(fill.instrument) { return; }

        let lots = fill.qty.raw() / RAW_QTY_PER_LOT;
        let price_raw = fill.price.raw() as i64;
        let cid: ClientOrderId = fill.client_order_id;

        match fill.side {
            Side::Buy => {
                self.inventory_lots += lots as i64;
                self.realised_pnl_raw -= price_raw * lots as i64;
                if self.bid_quote.as_ref().map(|q| q.ticket.id() == cid).unwrap_or(false) {
                    self.bid_quote = None;
                }
            }
            Side::Sell => {
                self.inventory_lots -= lots as i64;
                self.realised_pnl_raw += price_raw * lots as i64;
                if self.ask_quote.as_ref().map(|q| q.ticket.id() == cid).unwrap_or(false) {
                    self.ask_quote = None;
                }
            }
        }

        let pnl_rs = self.realised_pnl_raw as f64 / WIRE_PER_RUPEE;
        info!("FILL {:?} {} @ {:.4}  inv={}  pnl=Rs{:.2}",
            fill.side, lots, price_raw as f64 / WIRE_PER_PAISE,
            self.inventory_lots, pnl_rs);
    }

    // on_market_event fires for order add/modify/cancel — use as Hawkes signal
    fn on_market_event(&mut self, _ctx: &mut Ctx, instrument: InstrumentId,
                       _cause: BookChangeCause, _seq: u64, packet_ts: u64) {
        if self.instrument == Some(instrument) {
            self.h.record_event(packet_ts);
        }
    }
}
