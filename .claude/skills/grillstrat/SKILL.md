---
name: grillstrat
description: Grilling interview that turns a trader's idea into a working qtrade strategy (a `qtrade::Strategy` impl in src/strategy.rs), then builds it, backtests it and reads the reports. Asks its own questions, one round at a time, about whatever the idea leaves open (instruments, signal, orders, order tracking, partial fills, exits, logging, or anything the idea needs), each with a proposed solution in qtrade terms the user can accept or challenge. Use whenever someone wants to write, design, plan, change or review a qtrade strategy, mentions on_start/on_book/on_market_event/on_order_update, ctx.submit, OrderTicket, subscribe, or an MCX/CME/DGCX trading idea (market making, bracket, spread, signal-follower), or asks why a backtest got no fills or denied orders, even if they never say "grill".
---

# grillstrat (loader)

This file only locates the real skill. The skill itself ships inside qtrade,
so it always matches the qtrade version this project is locked to, and it
updates whenever the user runs `cargo update -p qtrade`.

## 1. Find the qtrade checkout

The Rust project is `/home/madhu/mrkt_mkng/my-strategy` (the folder with
`Cargo.toml`). "This project" below means that folder; run all `cargo` commands
there. To locate qtrade:

```bash
cd /home/madhu/mrkt_mkng/my-strategy && cargo metadata --format-version 1 | python3 -c "import json,sys; print(next(p['manifest_path'] for p in json.load(sys.stdin)['packages'] if p['name']=='qtrade'))"
```

It prints `<checkout>/qtrade/Cargo.toml`. `<checkout>` is the folder two levels
up from that file.

If it fails because qtrade hasn't been downloaded yet, run `cargo fetch` and
try again. If `cargo fetch` fails with an authentication error (qtrade is a
private repository), stop and tell the user: this machine has no GitHub
access to qtrade yet, and the project `README.md` section "Can't fetch
qtrade?" explains the fix. Nothing can be built until that's done either.

## 2. Load the real skill

Read `<checkout>/docs/strategy-writing/skill/grillstrat/SKILL.md` in full and
follow it as your instructions for this session, starting now. Its
`references/` folder is next to it in the checkout, not in this project.

If that file doesn't exist, the locked qtrade version is older than the
skill. Tell the user to run `cargo update -p qtrade` (which moves them to the
latest qtrade and may change the API under an existing strategy, so say that
too), then retry.

## Two rules that apply from the start

- **Only read the checkout; never edit it.** It's shared by every project on
  this machine and is replaced on the next fetch. Everything you write goes in
  this project.
- **Don't copy the skill into this project.** Always load it from the
  checkout, so it stays in step with qtrade.
