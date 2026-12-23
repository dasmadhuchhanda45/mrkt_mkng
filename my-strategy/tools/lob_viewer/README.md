# qtrade LOB Viewer

> Shipped with this project so research-mode runs (`mode = "research"`) can be inspected. It is a copy of the viewer the qtrade team maintains.

A single offline HTML page for troubleshooting a backtest: scrub through
time and compare **Cache's book** (what a strategy's `ctx.book()` saw)
against **SimExchange's book** (the venue's true state, otherwise only
reachable via `ctx.venue_book_for_debug`) for one instrument at a time.

Built for exactly one real problem: a strategy isn't filling (or is
filling somewhere that looks wrong), and there's no way to see, at the
exact moment an order was placed, whether the venue's real book actually
justified the outcome.

## Where the data comes from

Only `[run] mode = "research"` runs record anything here — a
normal `"backtest"` run never writes to a run's `lob/` folder at all.
Set `mode = "research"` in your config (see `docs/write_strategy.md` §13.8),
run it, and the run's own output folder gets a `lob/` subfolder next to
`events.log`/`orders.log`/`fills.log`/`report.txt`:

```
logs/qtrade/<timestamp>/
├── events.log
├── orders.log
├── fills.log
├── report.txt
└── lob/
    ├── run_meta.json
    ├── cache_NATURALGAS_FUT_561496.parquet
    ├── sim_NATURALGAS_FUT_561496.parquet
    ├── cache_NATURALGAS_FUT_CME_100000002.parquet
    └── sim_NATURALGAS_FUT_CME_100000002.parquet
```

`run_meta.json` carries the run's own configured order latencies
(`order_outbound_latency_ns`/`order_inbound_latency_ns`) — the viewer
reads it automatically to pre-fill the "order-arrival time" feature
below; nothing else needs it.

One `cache_<label>_<id>.parquet` / `sim_<label>_<id>.parquet` pair **per
instrument actually recorded** (2026-09-17) — a strategy tracking several
instruments (MCX + CME side by side, or several MCX contracts) gets a
separate pair for each, not one shared pair with an `instrument` column
to filter afterward. The numeric id suffix is what actually guarantees
two different instruments can never collide onto the same filename; the
label is there so you can tell them apart at a glance.

## Using this page

This page never opens as a bare `file://` URL — see the next section for
why, and start there before anything else.

**If your browser and the backtest run on the same machine**, the local
file pickers ("...or pick local files instead") work fine: pick the
`cache_<label>_<id>.parquet`/`sim_<label>_<id>.parquet` pair for the one
instrument you want from that run's `lob/` folder and click **Load picked
files**.

**If your browser is on a different machine than the files** — the real
case this was built for: a Windows machine with VS Code Remote-SSH'd into
the Linux box the backtest actually ran on. A file picker can **never**
reach the remote files here, no matter how this page itself got to your
browser — it only ever sees the browser's own local filesystem. Use
**Load from server** instead: type the path to each `.parquet` file
*relative to wherever this page's own server root is* (see below for what
that means concretely) and click it. This works because it's a plain HTTP
fetch over the same connection that's already serving you this page —
port-forwarding (or any other tunnel) that gets you this page at all
already gets you the data too.

Loading is deliberately **two steps**, not one — a full day's recording is
a million-plus rows per file, and reading every column of every row into a
JS object in one shot is exactly what crashes the browser tab with "Out of
Memory" on a file that size:

1. Open this page (see "serving this page" below).
2. Either **Load from server** (paths, see above) or **Load picked files**
   (local file pickers). This only reads `timestamp_ns`/`instrument` for
   every row — cheap even at millions of rows — and reports the real
   `t=<min> .. t=<max>` range so you know what to type next.
3. Pick an instrument (only instruments actually recorded appear) and
   optionally narrow the time range (raw nanosecond timestamps — copy one
   from `events.log`, which already prints them in this project's own
   `t=<ns>` format, or from the range this page just reported).
4. Click **Apply range**. *This* is the step that actually materializes
   full rows — only for the window you picked, via Parquet's own
   `rowStart`/`rowEnd`, not the whole file. Leaving both time fields blank
   materializes everything, same as before — past ~150,000 rows this page
   warns you first rather than silently trying and possibly crashing the
   tab; narrow the range if you see that warning.
5. Drag the seek bar. Both panels re-render to "the most recent known
   state as of this point in time" for each book independently — the gap
   you'll sometimes see between the two *is* the real thing to look at,
   not a rendering artifact: `Cache` is always built on `recorder_ts`,
   which genuinely lags `SimExchange`'s own `exchange_ts` by design (the
   whole reason the two are separate components at all). The seek bar's
   own positions are the *union* of both tables' real `timestamp_ns`
   values (the one true scheduler clock, not something derived) — each
   panel independently looks up "the most recent row at or before this
   position," so the two panels can and often will land on genuinely
   different real timestamps. Each panel's small caption line under its
   title (`as of t=... -- Nns behind seek`) shows exactly which real
   timestamp *that panel's* resolved row actually carries, since the
   seek label alone doesn't tell you that.
6. **Order-arrival time.** By default the SimExchange panel shows "right
   now" — the same instant as the Cache panel. But the book that actually
   decided a fill's outcome is the one at the moment the order *arrived*
   at the venue (`t + order_outbound_latency_ns`), not the moment the
   strategy called `ctx.submit()` — `SimExchange` holds every order
   `in_transit` for that long before it's actually live. Check "show
   order-arrival time instead of current time" to shift *only* the
   SimExchange panel forward by that latency (Cache's panel never shifts —
   it's genuinely what informed the decision at that instant). Loading via
   **Load from server** auto-fills the latency field from that run's own
   `lob/run_meta.json` (written alongside the Parquet files) — the exact
   `order_outbound_latency_ns` the run was actually configured with, not a
   number you have to remember and retype. The field stays editable if you
   want to explore a different hypothetical latency.
7. **Prev / Next.** The seek bar drags in variable-sized jumps depending
   on how wide it's rendered on screen — the **&larr; Prev** / **Next
   &rarr;** buttons either side of it step exactly one recorded change at
   a time, in either direction, so you can walk through a sequence of
   updates one by one without hunting for the exact drag position.
8. **What caused this row.** Each panel's "as of" caption line ends with
   `caused by: ...` — the real message that produced *that specific row*
   (`OrderAdd BUY qty=... @ ...`, `Trade aggressor=Sell qty=... @ ...`,
   `OrderMassDelete`, a CME snapshot replace, and so on). Cache and
   SimExchange resolve to their own rows independently, so their two
   captions will often name two different causes, at two different
   times — that's the same real recorder_ts/exchange_ts gap point 5
   above describes, made concrete instead of abstract.
9. **Block-granularity bars.** Each level's depth is drawn as a stack of
   fixed-size unit blocks, one per lot, not one continuously-scaled bar —
   a level with 5 lots shows 5 blocks, 10 lots shows 10, directly
   countable. Block size is shared across the whole chart so counts stay
   comparable between levels; if a level's quantity genuinely doesn't
   fit even at the smallest legible block size, its stack is capped and
   labelled `+N more` rather than silently shrunk past readability.
   Price spacing is **ordinal, not price-linear** (2026-09-18) — every
   level gets the same fixed-width slot regardless of how far apart its
   real price is from its neighbour, so labels never overlap even when
   the book has a real wide gap (e.g. a thin moment with a Rs10 spread).
   A chart wider than its own box scrolls horizontally rather than
   compress.
10. **Your own orders, SimExchange panel only, at their real queue
    position.** Each block in a level's stack renders in the *true*
    order of the real FIFO at that price — a real order, then yours,
    then another real order renders exactly that way, green in the
    middle of the stack, not grouped to one end. The label shows
    `(N mine)` for however many blocks in that level are actually yours.
    This is **never** shown on the Cache panel and **never** true for a
    real live strategy — the simulator only knows this because it's the
    one place that places your orders directly, with certain, structural
    knowledge of exactly where in the queue its own resting order sits
    (the equivalent question for a genuinely live venue is a separate,
    unsolved problem, since real market data is anonymous). Purely a research/debugging aid for understanding a backtest's
    own fills, nothing more.

## Serving this page (always required — never open the bare file)

This page loads its Parquet reader (`hyparquet`, vendored into
`hyparquet/` alongside this file — fully offline, no CDN, no build step)
via an ES module `import`. Browsers refuse that import from a bare
`file://` URL — a security restriction on module imports specifically,
not on reading local files. Serve it instead:

```bash
cd my-strategy   # your project's root -- not tools/lob_viewer itself
python3 -m http.server 8000
```

Serving from your **project root**, not this folder, is deliberate: it puts
both this page (`tools/lob_viewer/index.html`) and every run's output
(`logs/qtrade/<timestamp>/lob/*.parquet`) under the same server, so
**Load from server** paths are simple and relative, e.g.:

```
/logs/qtrade/20260917_101530/lob/cache_NATURALGAS_FUT_561496.parquet
/logs/qtrade/20260917_101530/lob/sim_NATURALGAS_FUT_561496.parquet
```

Then open `http://localhost:8000/tools/lob_viewer/index.html`.

**Working over SSH from Windows/VS Code:** the same `python3 -m
http.server` above, run in a Remote-SSH terminal, plus VS Code's own port
forwarding (the **PORTS** tab, bottom panel — usually auto-detects the
open port; forward `8000` by hand if it doesn't) gets you a normal
`http://localhost:8000/...` URL in a real browser on your Windows machine.
No file-copying, no SMB share, no extension needed — this is the one
setup this whole "Load from server" flow exists for.

## Format notes, if you're reading the Parquet files with something else

Both files share one schema: `timestamp_ns, seq, instrument, venue,
currency, side, cause, bid0_price, bid0_qty, ask0_price, ask0_qty, ...`
through `bid4`/`ask4`, then `bid0_fifo, ask0_fifo, ...` through
`bid4_fifo`/`ask4_fifo` (5 levels). All
price/qty columns are **raw wire units**, not display units —
`currency` (`"INR"`/`"USD"`; files recorded before 2026-09-21 spell them `"Inr"`/`"Usd"`, and the viewer accepts both) says which conversion applies
(`raw / 100_000_000` for MCX rupees; `raw / 100` for CME dollars and for DGCX,
where it is US cents per 100 INR; the scales are unrelated, so never compare
raw prices across venues).
A price/qty of exactly `i64::MIN` means "no level here" (a book thinner
than 5 levels on that side) — not a real value, and not a Parquet `null`
either (a sentinel was chosen over `OPTIONAL` columns). `cause` is a free-text description of the real
message that produced the row (2026-09-17). `bid{i}_fifo`/`ask{i}_fifo`
(2026-09-18, replacing an earlier, less accurate aggregate-only
`own_bid{i}_qty`/`own_ask{i}_qty` pair) are strings, `"qty1,qty2*,..."`
— the level's real FIFO, front (would fill first) to back, a trailing
`*` marking a slot that's ours. Empty string, not sentinelled, means "no
FIFO data" — always empty in a `cache_*.parquet` file specifically,
since Cache never has this knowledge by construction. A file recorded
before 2026-09-18 simply doesn't have these columns (or has the older
`own_bid{i}_qty`/`own_ask{i}_qty` aggregate ones instead); this page
treats either case's absence as "no breakdown available" rather than
erroring.

`hyparquet/` is vendored from https://github.com/hyparam/hyparquet
(MIT license, `hyparquet/LICENSE`), pinned at v1.14.0, unmodified.
