//! **Three venues, one book-update handler that only logs prices.**
//!
//! Subscribes to the nearest-expiry future on each venue and, on every
//! change to the top 3 price levels, logs those prices:
//!
//! | Venue | Instrument | Levels a real feed gives |
//! |---|---|---|
//! | MCX  | CRUDEOIL | full book; top 3 each side |
//! | CME  | CRUDEOIL | 5-level snapshots; top 3 each side |
//! | DGCX | DINR (INR/USD future) | top of book only; 1 level each side |
//!
//! **It never places an order** (CME and DGCX are read-only anyway) and it
//! reads nothing but prices. A line is logged only when the printed prices change
//! (`LOG_ONLY_PRICE_CHANGES`); the summary still counts every handler call. It exists to show what a book-update handler
//! sees on each venue, side by side, and to check all three feeds arrive
//! and interleave in time.
//!
//! **Log window.** Only updates between `LOG_START_IST_SECS` and
//! `LOG_END_IST_SECS` (seconds after IST midnight) are logged: 09:00 to
//! 12:00 IST, three trading hours. The IST day is taken from the first
//! update the strategy sees, so it works for whichever day is replayed.
//! The strategy cannot stop the run early, so `configs/three_venue_book_logger.toml`
//! caps `max_outer_records` to roughly this window.
//!
//! Run it (15_09_2026 is the day CME data exists for):
//!   cargo run --release --example three_venue_book_logger -- configs/three_venue_book_logger.toml
//! then read `logs/qtrade/<latest>/events.log`.
//!
//! **Prices are printed in each venue's own units** (converted from raw
//! wire integers, never compared across venues):
//! MCX in rupees, CME in US dollars, DGCX in US cents per 100 INR.

use qtrade::logging;
use qtrade::{
    Book, BookState, Ctx, Currency, Depth, InstrumentId, PriceLevel, StartCtx, Strategy, Venue,
};

const COMPONENT: &str = "ThreeVenueBookLogger";
const LEVELS: usize = 3;
/// `Depth::Top(3)` wakes the handler on any change to the top 3 levels, including
/// quantity-only changes, which print as an identical price line (about 87% of calls on a
/// real day). `true` logs a line only when the printed prices differ from the last one for
/// that venue; `false` logs every handler call.
const LOG_ONLY_PRICE_CHANGES: bool = true;
/// 09:00:00 IST and 12:00:00 IST, as seconds after IST midnight.
const LOG_START_IST_SECS: u64 = 9 * 3600;
const LOG_END_IST_SECS: u64 = 12 * 3600;

const IST_OFFSET_NS: u64 = 19_800 * 1_000_000_000;
const DAY_NS: u64 = 86_400 * 1_000_000_000;

pub struct ThreeVenueBookLogger {
    /// MCX, CME, DGCX -- index order used by `counts` and `last_logged`.
    ids: [InstrumentId; 3],
    /// `(start_ns, end_ns)` of the log window, fixed on the first update.
    window: Option<(u64, u64)>,
    /// Handler calls inside the window, and lines actually logged, per venue.
    calls: [u64; 3],
    counts: [u64; 3],
    last_line: [String; 3],
    first_logged_ns: Option<u64>,
    last_logged_ns: u64,
    end_reported: bool,
}

impl ThreeVenueBookLogger {
    pub fn new() -> Self {
        Self {
            ids: [InstrumentId(0); 3],
            window: None,
            calls: [0; 3],
            counts: [0; 3],
            last_line: Default::default(),
            first_logged_ns: None,
            last_logged_ns: 0,
            end_reported: false,
        }
    }
}

/// Raw wire price -> the number printed, in the venue's own unit.
fn real_price(raw: i64, currency: Currency) -> f64 {
    match currency {
        Currency::INR => raw as f64 / 100_000_000.0, // MCX: rupees
        Currency::USD => raw as f64 / 100.0,         // CME dollars; DGCX cents per 100 INR
    }
}

fn prices(levels: &[PriceLevel], currency: Currency) -> String {
    if levels.is_empty() {
        return "-".to_string();
    }
    levels
        .iter()
        .map(|l| format!("{:.2}", real_price(l.price.raw(), currency)))
        .collect::<Vec<_>>()
        .join(", ")
}

impl Strategy for ThreeVenueBookLogger {
    fn on_start(&mut self, ctx: &mut StartCtx) {
        // Define + filter, once per venue. Each panics loudly, naming what
        // was asked for, if it is not a real instrument today.
        let mcx = ctx
            .instruments()
            .venue(Venue::MCX)
            .underlying("CRUDEOIL")
            .kind_is_future()
            .front_n_expiries(1)
            .one();
        let cme = ctx
            .instruments()
            .venue(Venue::CME)
            .underlying("CRUDEOIL")
            .kind_is_future()
            .front_n_expiries(1)
            .one();
        let dinr = ctx
            .instruments()
            .venue(Venue::DGCX)
            .underlying("DINR")
            .kind_is_future()
            .front_n_expiries(1)
            .one();

        // Top(3): woken whenever the best 3 levels change. (DGCX only ever
        // has level 0, so for it this is the touch.)
        for id in [mcx, cme, dinr] {
            ctx.subscribe(id, Depth::Top(LEVELS as u8));
        }
        self.ids = [mcx, cme, dinr];
        tracing::info!(
            "{}",
            logging::line(
                COMPONENT,
                None,
                "SUBSCRIBE",
                &format!(
                    "mcx={} cme={} dgcx={} depth=Top({LEVELS})",
                    mcx.0, cme.0, dinr.0
                )
            )
        );
    }

    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, seq: u64, _packet_ts: u64) {
        let Some(idx) = self.ids.iter().position(|&i| i == instrument) else {
            return;
        };
        let now = ctx.now();

        let (start, end) = *self.window.get_or_insert_with(|| {
            let ist_midnight = (now + IST_OFFSET_NS) / DAY_NS * DAY_NS - IST_OFFSET_NS;
            (
                ist_midnight + LOG_START_IST_SECS * 1_000_000_000,
                ist_midnight + LOG_END_IST_SECS * 1_000_000_000,
            )
        });
        if now < start {
            return;
        }
        if now >= end {
            if !self.end_reported {
                self.end_reported = true;
                tracing::info!("{}", logging::line(COMPONENT, Some(now), "WINDOW_END", &format!("first update at/after 12:00 IST; event seq={seq} (use to size max_outer_records)")));
            }
            return;
        }

        let Some(book) = ctx.book(instrument) else {
            return;
        };
        if book.state() != BookState::Ok {
            return;
        }
        let currency = ctx
            .refdata()
            .get(instrument)
            .map(|i| i.currency)
            .unwrap_or(Currency::INR);
        let (bids, asks) = book.depth_split(LEVELS);

        self.calls[idx] += 1;
        let text = format!(
            "{currency} bids=[{}] asks=[{}]",
            prices(&bids, currency),
            prices(&asks, currency)
        );
        if LOG_ONLY_PRICE_CHANGES && self.last_line[idx] == text {
            return;
        }
        let label = ["MCX  CRUDEOIL", "CME  CRUDEOIL", "DGCX DINR"][idx];
        tracing::info!(
            "{}",
            logging::line(COMPONENT, Some(now), "BOOK", &format!("{label:<13} {text}"))
        );
        self.last_line[idx] = text;

        self.counts[idx] += 1;
        self.first_logged_ns.get_or_insert(now);
        self.last_logged_ns = now;
    }

    fn on_stop(&mut self, _ctx: &mut Ctx) {
        tracing::info!(
            "{}",
            logging::line(
                COMPONENT,
                None,
                "SUMMARY",
                &format!(
                    "handler calls in window / lines logged: MCX={}/{} CME={}/{} DGCX={}/{}",
                    self.calls[0],
                    self.counts[0],
                    self.calls[1],
                    self.counts[1],
                    self.calls[2],
                    self.counts[2]
                )
            )
        );
    }
}

fn main() -> std::process::ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let Some(config_path) = args.get(1) else {
        eprintln!("usage: three_venue_book_logger <config-file>");
        return std::process::ExitCode::FAILURE;
    };
    match qtrade::run_backtest(
        std::path::Path::new(config_path),
        ThreeVenueBookLogger::new(),
    ) {
        Ok(_) => std::process::ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            std::process::ExitCode::FAILURE
        }
    }
}
