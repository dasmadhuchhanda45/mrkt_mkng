# qtrade strategy project

A strategy for **qtrade**, a backtester for MCX commodity futures. qtrade replays
real recorded market data and runs your strategy against it with realistic queue
position, order latency and transaction costs. MCX is the venue you trade; CME
and DGCX are read-only pricing signals you can also read.

You do not need, and will not see, the engine's source: qtrade is a library your
project depends on. This file takes you from nothing to a first successful run.
The complete reference for writing a strategy is [`docs/write_strategy.md`](docs/write_strategy.md),
the only one — start with its Quickstart section once you're past step 5 below.

**If you already have a generated project** (i.e. you are reading this file
inside `my-strategy/`, not on GitHub), you have done steps 1-2; continue from
step 3.

---

## Prerequisites

**Rust.** Check:

```bash
rustc --version
cargo --version
```

If those fail, install with [rustup](https://rustup.rs):

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
```

**Recorded capture data**, readable on disk: a directory of MCX `.bin` capture
files plus a `CONTRACT/<DD_MM_YYYY>/MCXScrips.bcp` subfolder per day (on this
machine, `/mnt/MCX_Recording_Files`; CME at `/mnt/cme_feeder_<date>.bin`, DGCX at
`/mnt/DGCX_Recording_Files`). MCX is the venue you trade. CME and DGCX are
optional, read-only pricing signals (step 6). This is the shared recorded market
data qtrade backtests against; you do not create it.

**A GitHub account with access to `RmoneyQuant/QTrade`**, because `cargo build`
fetches qtrade straight from that repo via git -- it is **private**, so this is
the step most likely to fail on a machine that has never talked to GitHub
before. You never open or edit the repo itself, but git still has to
authenticate to clone it. See Troubleshooting below if `cargo build`/`cargo
generate` fails with a git/credential error before anything compiles.

---

## 1. Install `cargo-generate`

One time:

```bash
cargo install cargo-generate
```

## 2. Generate your project

```bash
cargo generate --git https://github.com/RmoneyQuant/qtrade-strategy-template --name my-strategy
cd my-strategy
```

You are asked two questions:

1. **Which trading day** (`DD_MM_YYYY`, e.g. `21_08_2026`) the starter config should
   use. Any day that exists under `/mnt/MCX_Recording_Files/CONTRACT/` works.
2. **Is that day 15_09_2026 or later?** (`true`/`false`). Recordings from
   15_09_2026 on carry a different recorder clock and need a config switch, which
   this answer sets for you (see Troubleshooting).

You get a small, self-contained Rust project:

```
my-strategy/
├── Cargo.toml        depends on qtrade (git) and tracing
├── config.toml       the run config: one line to edit (step 3)
├── src/
│   ├── main.rs       thin entry point, calls qtrade::run_backtest
│   └── strategy.rs   <-- a real, working strategy. This is what you edit.
├── examples/         three_venue_book_logger.rs: reads MCX, CME and DGCX together
├── configs/          the config for that example
├── tools/lob_viewer/ the research-mode viewer (step 7)
├── docs/             this repo's docs, including write_strategy.md
└── .claude/skills/grillstrat/   the /grillstrat skill loader for Claude Code (end of this file)

```

## 3. Point the config at the data

Open `config.toml` and edit one line:

```toml
mcx_recorded_eobi_feed_directory = "/mnt/MCX_Recording_Files"
```

Leave the rest. You never name a capture file: qtrade works out which stream file
carries your instruments from what your strategy subscribes to, and fails loudly,
by name, if something needed is missing.

## 4. Run the starter strategy, unmodified

Before writing anything, confirm the whole chain works:

```bash
cargo build --release
cargo run --release -- config.toml     # the binary is named after your project, in target/release/
```

Expected: a run banner, a subscription to `NATURALGAS`, one order, and at the end

```
>> Successfully completed backtest
```

plus a new folder `logs/qtrade/<timestamp>/` holding `events.log`, `orders.csv`,
`fills.csv`, `tax_report.csv` and `report.txt`. `report.txt` begins with the exact config the run
used (your file as written, plus every resolved default), so you can always tell
what a report came from. If this step does not finish cleanly, stop and fix it
first; everything below assumes it works.

**A second run of the same day is faster.** The first run keeps a local copy of
the day's market data for your instruments in `.qtrade_cache/` (git ignores it);
later runs of the same day and instruments read it instead of the recordings,
with identical results. `report.txt` says which was used (`--- feed source ---`).
It takes several GB per day and old days aren't deleted automatically.

## 5. Write your own strategy

Open `src/strategy.rs`. You implement one trait, `qtrade::Strategy`. Two methods
are enough to start:

```rust
use qtrade::{Ctx, Depth, InstrumentId, StartCtx, Strategy};

impl Strategy for MyStrategy {
    // Called once, before any market data: the ONLY place you declare
    // which instruments you want.
    fn on_start(&mut self, ctx: &mut StartCtx) {
        let id = ctx.resolve("NATURALGAS"); // MCX front-month future, by name
        ctx.subscribe(id, Depth::Bbo);
        self.instrument = Some(id);
    }

    // Called whenever the subscribed instrument's book changes. Read the book,
    // check your position and P&L, submit/cancel/modify here.
    fn on_book(&mut self, ctx: &mut Ctx, instrument: InstrumentId, _seq: u64, _t: u64) {
        // your logic
    }
}
```

Every request either resolves to a real instrument or stops the run immediately,
naming exactly what was wrong. There is no silent "nothing happened" failure mode
anywhere in the engine, on purpose. Anything beyond "front-month MCX future by
name" (a specific Option, a specific expiry, another venue) goes through
`ctx.instruments()`; see [`docs/write_strategy.md`](docs/write_strategy.md) §4.

### Settings in a params file (optional)

Instead of constants in `src/strategy.rs`, your strategy can read its settings
(lot size, thresholds, tick offsets, times) from a TOML file. Changing them is
then an edit to that file and a re-run of the **same binary**: no rebuild.

1. In `src/strategy.rs`, declare the parameters (`declare_params`) and receive
   their values (`apply_params`, called before `on_start`).
2. Write a params file, e.g. `params/normal.toml`, with every declared name:
   `lots = 1`, `entry_offset_ticks = 3`, `square_off_at = "23:25:00"`.
3. In `config.toml`, uncomment and set
   `strategy_params = "params/normal.toml"`.

qtrade checks the file before reading any data: a missing or misspelt name
stops the run and lists what the strategy expects. Each `report.txt` records
the file, its values and a `params_hash`.
`cargo run --release -- --describe-params` lists your strategy's parameters.
The starter strategy declares none, so leave `strategy_params` commented out
until yours does. Full guide: [`docs/write_strategy.md`](docs/write_strategy.md)
§13.9.

## 6. Reading CME and DGCX as well (optional)

MCX is the only venue you can trade. CME (crude, natural gas) and DGCX (the
INR/USD future, symbol `DINR`) are **read-only pricing signals**: subscribe and
read their books, but any order on them is denied. Same three steps, different venue:

```rust
let cme  = ctx.instruments().venue(Venue::CME ).underlying("CRUDEOIL").kind_is_future().front_n_expiries(1).one();
let dinr = ctx.instruments().venue(Venue::DGCX).underlying("DINR"    ).kind_is_future().front_n_expiries(1).one();
ctx.subscribe(cme,  Depth::Bbo);
ctx.subscribe(dinr, Depth::Bbo);
```

Add the data locations to `config.toml` (the file has them commented out):

```toml
cme_recorded_feed_directory  = "/mnt"                          # reads /mnt/cme_feeder_<date>.bin
dgcx_recorded_feed_directory = "/mnt/DGCX_Recording_Files"
dgcx_contract_path = "/tmp/DGCX_Contract_file_qTrade/DGCX_Contract_DINR_sep2026"
```

Two things to know. Prices are on **different scales per venue** (MCX rupees at
1e8; CME dollars at 100; DGCX cents per 100 INR at 100): convert each before
comparing (guide §7.5). And DGCX's own contract file has a stale expiry, so the
run stops with a clear message unless `dgcx_contract_path` points at the corrected
copy above (one line: `1234,DINR-20260928,20260928,2,2`; `/tmp` is cleared on
reboot, so recreate it if missing).

A complete, runnable example that reads all three at once is in your project:

```bash
cargo run --release --example three_venue_book_logger -- configs/three_venue_book_logger.toml
```

## 7. Research mode and the LOB viewer

To investigate a run ("why didn't this order fill?"), set `mode = "research"` in
`config.toml`. It is the same replay engine as `"backtest"`, plus one thing: every
change to the book you saw (Cache) and to the simulated exchange's true book is
recorded as Parquet under `logs/qtrade/<timestamp>/lob/`, one pair per instrument.
The viewer for those files is already in your project:

```bash
cd my-strategy
python3 -m http.server 8000
# open http://localhost:8000/tools/lob_viewer/index.html
```

Enter the paths of one instrument's `cache_...parquet` and `sim_...parquet`
(e.g. `/logs/qtrade/<timestamp>/lob/cache_CRUDEOIL_FUT_565899.parquet`), click
**Load from server**, and step through time. Your own resting orders show at their
true queue position. Details: `tools/lob_viewer/README.md` and guide §13.8. Switch
`mode` back to `"backtest"` for real results; research recordings are for your eyes
only.

## 8. The full reference

| Read | For |
|---|---|
| [`docs/write_strategy.md`](docs/write_strategy.md) | **The complete guide**: the `Strategy` trait, reading books, every order type, units, config keys, reports, common mistakes. Start with its Quickstart section. |
| `examples/three_venue_book_logger.rs` | A runnable example reading MCX, CME and DGCX together (step 6) |
| `tools/lob_viewer/` | The LOB viewer for `mode = "research"` runs (step 7) |
| `cargo doc --open` | The exact signature of everything qtrade exposes |

---

## Troubleshooting

| You see | Cause and fix |
|---|---|
| `FATAL: implausible feed-latency delta ... delta=37000...ns` (or a large negative one) at the first record | The recorder clock changed on 15_09_2026. For days from then on set `recorder_clock_is_tai = true` in `config.toml`; for earlier days keep it `false`. A capture file that mixes both clocks (seen on `16_09_2026`, MCX stream 2) fails at its first record and cannot be used as it is. |
| `DGCX contract token ... expired ... the DGCX_Contract file's expiry is stale` | Set `dgcx_contract_path` to the corrected file (step 6). |
| `subscribed to ... instrument(s) but [run].cme_recorded_feed_directory was never set` (or `dgcx_...`) | You subscribed to that venue without giving its data directory (step 6). |
| `missing parameter(s)`, `unknown parameter ... did you mean`, or `rejected by the strategy` | The params file doesn't match what your strategy declares, or a value failed its check. The message lists the declared parameters; fix the file. |
| `[run].strategy_params = ... is set, but this strategy declares no parameters` | Comment out `strategy_params` in `config.toml`, or declare the parameters in your strategy. |
| `[run] missing required key mcx_recorded_eobi_feed_directory` | Your `config.toml` uses the old key `recording_dir`: rename it (and `cme_recording_dir` / `dgcx_recording_dir` to `cme_recorded_feed_directory` / `dgcx_recorded_feed_directory`). |
| A panic naming an instrument in `on_start` | That underlying, expiry or venue does not exist on that day's reference data. It is meant to be loud; fix the name. |
| `use of undeclared crate ... tracing` | `tracing` must be in `[dependencies]` (the generated project has it). |
| `error: failed to get `qtrade` as a dependency`, or a git error mentioning `credential.helper`, `could not read Username`, or `Authentication failed` -- on the very first `cargo build` or `cargo generate`, before anything compiles | `RmoneyQuant/QTrade` is **private**; this machine has no GitHub credentials that grant access to it. Any downstream error (a missing binary under `target/`, etc.) is just a symptom of the fetch never having happened -- fix this, not that. See "Can't fetch qtrade?" below. |

### Can't fetch qtrade? (`cargo build`/`cargo generate` fails before anything compiles)

`Cargo.toml` pulls qtrade straight from `https://github.com/RmoneyQuant/QTrade`
over HTTPS, and that repo is **private**. On a machine that has never
authenticated to GitHub, git has no credentials for it and the fetch fails --
which then looks like a build failure, because nothing downstream of a failed
dependency fetch exists yet. Pick one fix:

1. **SSH**, if your GitHub account already has a key added. Change the `qtrade`
   line in `Cargo.toml` to:
   ```toml
   qtrade = { git = "ssh://git@github.com/RmoneyQuant/QTrade", branch = "dev" }
   ```
   Confirm `ssh -T git@github.com` succeeds first.
2. **A Personal Access Token**, if you don't have SSH set up. Generate one on
   GitHub (repo scope, access to `RmoneyQuant/QTrade`), then either:
   - `git clone https://<token>@github.com/RmoneyQuant/QTrade` once, to cache
     it via your system's credential helper, or
   - add this to `~/.cargo/config.toml` so Cargo shells out to your system
     `git` (and whatever credential helper or PAT it already has) instead of
     using its own:
     ```toml
     [net]
     git-fetch-with-cli = true
     ```
3. **Ask whoever gave you access to this project** which of the above they
   expect you to use. This is a one-time, per-machine setup step -- nothing in
   this template can do it for you.

## Updating qtrade

`Cargo.toml` tracks qtrade's `dev` branch, a moving target. `cargo update -p qtrade`
pulls the latest engine, strategy guide and `/grillstrat` skill together. To freeze a version, pin a commit:

```toml
qtrade = { git = "https://github.com/RmoneyQuant/QTrade", rev = "<commit-sha>" }
```

## The `/grillstrat` skill (Claude Code)

If you use [Claude Code](https://claude.com/claude-code), this project ships a
skill that helps you write a strategy by interviewing you about it. Describe
your idea, and Claude asks one round of questions at a time about whatever the
idea leaves open: instruments, the signal, each order's type, price and size,
how every order is tracked (fills, partial fills, cancels, rejections), exits
and end of day, and logging. Every question comes with a proposed answer in
qtrade's real API, which you can accept, change or challenge. Once everything
is settled, it writes `src/strategy.rs`, builds it, runs a short backtest and
reads the reports with you.

### Using it

Open Claude Code in your project folder, then either:

```
/grillstrat passive buy on NATURALGAS 1 tick below best bid, exit 2 ticks above my fill
```

or just ask for help with a strategy ("help me write a CRUDEOIL market maker
that uses CME crude as a signal"); the skill starts on its own. It also reviews
an existing strategy ("review my src/strategy.rs") and helps with backtest
results ("why did I get no fills?").

The first time, Claude Code may ask permission to read files under
`~/.cargo/`. That's where the skill itself lives (see below). Allow it.

### How it's installed

The skill lives inside qtrade, so it always matches the qtrade version your
project is locked to. Your project only holds a small loader,
`.claude/skills/grillstrat/SKILL.md`, which finds your qtrade download and loads
the skill from there. Don't edit that file, and don't copy the skill into your
project; it would stop updating.

**New projects** (generated from this template after the skill was added):
the loader is already in `.claude/skills/grillstrat/`. The skill itself
arrives with qtrade, so qtrade must have been downloaded once:

- **If you've done step 4** (`cargo build`), it has. Nothing to do.
- **If you want to use `/grillstrat` before your first build**, download qtrade
  first, from your project folder:
  ```bash
  cargo fetch
  ```

If `cargo fetch` or `cargo build` fails with a git or authentication error, see
"Can't fetch qtrade?" in Troubleshooting. The skill can't load until qtrade is
downloaded.


**Existing projects** (generated before the skill existed): one-time setup,
from your project folder:

```bash
# 1. Update qtrade: this brings the skill itself
cargo update -p qtrade

# 2. Add the loader from this template (touches nothing else in your project)
git remote add template https://github.com/RmoneyQuant/qtrade-strategy-template.git
git fetch template
git checkout template/main -- .claude/skills/grillstrat
```

Then start a new Claude Code session in the project and type `/grillstrat`.

> `cargo update -p qtrade` also updates the engine. If you already have a
> strategy, it may need small fixes for API changes since your last update
> (for example, `OrderEventRecord`'s `price` field is now `order_price` and
> `fill_price`). `cargo build` will point at them, and `/grillstrat` can help
> fix them.

### Keeping it up to date

```bash
cargo update -p qtrade
```

That's all. It updates the engine, the strategy guide and the skill together.
Start a new Claude Code session afterwards to pick up the new version.

### If it doesn't work

| You see | Cause and fix |
|---|---|
| `/grillstrat` isn't in the `/` list | The loader is missing, or the session started before you added it. Check `.claude/skills/grillstrat/SKILL.md` exists, then start a new Claude Code session in the project folder. |
| Claude says your qtrade is older than the skill | Your `Cargo.lock` pins a qtrade from before the skill. Run `cargo update -p qtrade`. |
| Claude can't find the qtrade source, or `cargo fetch` fails with an authentication error | qtrade hasn't been downloaded yet, usually because of GitHub credentials. See "Can't fetch qtrade?" above. |
| `git remote add template` says the remote already exists | You've done it before. Skip that line and run the other two. |
