#!/usr/bin/env bash
# Calibrates all three models on the training days in common.py (TRAIN_DAYS).
# Decoding reads ~11 GB per day from the NAS (about 100 MB/s in total); results go to results/.
set -euo pipefail
cd "$(dirname "$0")"
PY=.venv/bin/python
[ -x "$PY" ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
WORKERS=${WORKERS:-8} $PY decode_tbt.py      # 1. RELIANCE messages per day  -> data/msgs/
$PY replay.py                                 # 2. order book replay          -> data/features/
[ "${KEEP_MSGS:-0}" = 1 ] || rm -f data/msgs/*.npz   # raw messages are only needed by replay.py
$PY fit_hawkes.py                             # 3a. Hawkes MLE                 -> results/hawkes.json
$PY fit_queue.py                              # 3b. queue fill model           -> results/queue.json
$PY fit_as.py                                 # 3c. Avellaneda-Stoikov inputs  -> results/as.json
$PY compare.py                                # 4. vs strategy.rs              -> results/report.md, params.json
