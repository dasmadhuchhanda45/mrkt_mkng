"""Shared paths, dates and constants for the RELIANCE (NSE CM) model calibration."""
import datetime as dt
import os
import re

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
MSGS = os.path.join(DATA, "msgs")          # RELIANCE messages per day (decode_tbt.py)
FEATURES = os.path.join(DATA, "features")  # book-replay outputs per day (replay.py)
RESULTS = os.path.join(ROOT, "results")

TBT_DIR = "/nas/50.30/NSE_CM"
CONTRACT_DIR = "/nas/50.30/CONTRACT"
SYMBOL, SERIES = "RELIANCE", "EQ"

# Training days: 4 consecutive trading days (5 Nov 2025 was a holiday), to keep
# disk use small. The last one is held out to test the queue model.
TRAIN_DAYS = [dt.date(2025, 11, 3), dt.date(2025, 11, 4), dt.date(2025, 11, 6), dt.date(2025, 11, 7)]
TRAIN_START, TRAIN_END = TRAIN_DAYS[0], TRAIN_DAYS[-1]

# Continuous trading for RELIANCE (closing-auction eligible): 09:15 to 15:15 IST.
# Exchange timestamps count ns from 1980-01-01 00:00 IST, so time of day in IST
# is exch_ts mod one day.
DAY_NS = 86_400 * 10**9
SESSION_START_NS = (9 * 3600 + 15 * 60) * 10**9
SESSION_END_NS = (15 * 3600 + 15 * 60) * 10**9
EXCH_TO_UTC_NS = (315_532_800 - 19_800) * 10**9

# Hard-coded values in my-strategy/src/strategy.rs (Params::default).
HARDCODED = {
    "gamma": 0.1,
    "kappa": 2000.0,          # 1 / fractional spread
    "mu_per_ns": 1e-9,        # combined Hawkes, events per ns
    "alpha_per_ns": 0.4e-9,
    "beta_per_ns": 2.0e-9,
    "sigma_floor_per_sqrt_ns": 2.1e-9,
    "t_session_ns": 2.25e13,
    "max_inventory": 50,
    "flat_spread_min_ticks": 2,
    "default_tick_rupees": 0.05,
}


def ddmmyyyy(d):
    return d.strftime("%d_%m_%Y")


def token_and_stream(d):
    """RELIANCE EQ token and its CM stream, from that day's contract master."""
    path = os.path.join(CONTRACT_DIR, ddmmyyyy(d), "cm_contract_stream_info.csv")
    with open(path) as f:
        for line in f:
            p = line.strip().split(",")
            if len(p) >= 8 and p[4] == SYMBOL and p[7] == SERIES:
                return int(p[2]), int(p[1])
    raise RuntimeError(f"{SYMBOL} {SERIES} not in {path}")


def tbt_path(d, stream):
    return os.path.join(TBT_DIR, f"Feed_CM_StreamID_{stream}_{ddmmyyyy(d)}.bin")


def training_days():
    return list(TRAIN_DAYS)


def full_days(start, end, min_bytes=5 * 10**9):
    """Weekdays with a full-size recording. Small files (holidays, Saturday
    test sessions, the Muhurat session) are left out."""
    days = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            try:
                tok, stream = token_and_stream(d)
                if os.path.getsize(tbt_path(d, stream)) >= min_bytes:
                    days.append(d)
            except (OSError, RuntimeError):
                pass
        d += dt.timedelta(days=1)
    return days


def parse_day(s):
    return dt.datetime.strptime(s, "%d_%m_%Y").date()
