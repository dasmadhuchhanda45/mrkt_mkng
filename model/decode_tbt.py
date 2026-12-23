"""Step 1: extract RELIANCE's messages from the 50.30 NSE CM tick-by-tick files.

Record format (NSE MTBT + recorder trailer, little-endian), as QTrade decodes it:
  +0 msg_len u16 | +2 stream u16 | +4 seq u32 | +8 type u8 | body | trailer: local_ts u64, flag u8
  order (N/M/X, 47 bytes): +9 exch_ts u64, +17 order_id f64, +25 token i32, +29 side u8, +30 price i32, +34 qty i32
  trade (T/C, 54 bytes):   +9 exch_ts u64, +17 buy_id f64, +25 sell_id f64, +33 token i32, +37 price i32, +41 qty i32
A lone ' ' byte where a record should start is padding.

Output data/msgs/<DD_MM_YYYY>.npz, in file order (NSE's sequence order).
Usage: decode_tbt.py [DD_MM_YYYY ...]   (default: every training day; existing files are kept)
"""
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from numba import njit

import common as C

CHUNK = 1 << 28  # 256 MB


@njit(cache=True)
def _scan(buf, n, token, out_i8, out_u8, out_f8, k, last_seq):
    """Decodes whole records in buf[:n]. Returns (bytes consumed, rows kept, last seq, seq gaps, bad length flag)."""
    pos = 0
    gaps = 0
    while pos < n:
        if buf[pos] == 0x20:
            pos += 1
            continue
        if pos + 2 > n:
            break
        ln = buf[pos] | (buf[pos + 1] << 8)
        if ln < 18 or ln > 1024:
            return pos, k, last_seq, gaps, 1
        if pos + ln > n:
            break
        seq = buf[pos + 4] | (buf[pos + 5] << 8) | (buf[pos + 6] << 16) | (np.int64(buf[pos + 7]) << 24)
        if seq != 0:
            if last_seq != 0 and seq != last_seq + 1:
                gaps += 1
            last_seq = seq
        t = buf[pos + 8]
        if (ln == 47 and (t == 78 or t == 77 or t == 88)) or (ln == 54 and (t == 84 or t == 67)):
            tok_off = 25 if ln == 47 else 33
            tok = np.int32(buf[pos + tok_off] | (buf[pos + tok_off + 1] << 8) | (buf[pos + tok_off + 2] << 16) | (np.int64(buf[pos + tok_off + 3]) << 24))
            if tok == token:
                exch = np.int64(0)
                for b in range(8):
                    exch |= np.int64(buf[pos + 9 + b]) << (8 * b)
                loc = np.int64(0)
                for b in range(8):
                    loc |= np.int64(buf[pos + ln - 9 + b]) << (8 * b)
                out_i8[k, 0] = exch
                out_i8[k, 1] = loc
                out_u8[k, 0] = t
                if ln == 47:
                    out_f8[k, 0] = buf[pos + 17:pos + 25].view(np.float64)[0]
                    out_f8[k, 1] = 0.0
                    out_u8[k, 1] = buf[pos + 29]
                    out_i8[k, 2] = buf[pos + 30:pos + 34].view(np.int32)[0]
                    out_i8[k, 3] = buf[pos + 34:pos + 38].view(np.int32)[0]
                else:
                    out_f8[k, 0] = buf[pos + 17:pos + 25].view(np.float64)[0]
                    out_f8[k, 1] = buf[pos + 25:pos + 33].view(np.float64)[0]
                    out_u8[k, 1] = 0
                    out_i8[k, 2] = buf[pos + 37:pos + 41].view(np.int32)[0]
                    out_i8[k, 3] = buf[pos + 41:pos + 45].view(np.int32)[0]
                k += 1
                if k == out_i8.shape[0]:
                    return pos + ln, k, last_seq, gaps, 2
        pos += ln
    return pos, k, last_seq, gaps, 0


def decode_day(day_str):
    d = C.parse_day(day_str)
    dst = os.path.join(C.MSGS, f"{day_str}.npz")
    if os.path.exists(dst):
        return f"{day_str}: exists"
    token, stream = C.token_and_stream(d)
    src = C.tbt_path(d, stream)
    t0 = time.time()
    cap = 4_000_000
    i8 = np.zeros((cap, 4), np.int64)
    u8 = np.zeros((cap, 2), np.uint8)
    f8 = np.zeros((cap, 2), np.float64)
    k, last_seq, gaps, total_bytes = 0, 0, 0, 0
    carry = b""
    with open(src, "rb", buffering=0) as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk and not carry:
                break
            buf = np.frombuffer(carry + chunk, dtype=np.uint8)
            while True:
                used, k, last_seq, g, flag = _scan(buf, len(buf), token, i8, u8, f8, k, last_seq)
                gaps += g
                if flag == 2:  # output full: grow and continue from where it stopped
                    cap *= 2
                    i8 = np.concatenate([i8, np.zeros_like(i8)])
                    u8 = np.concatenate([u8, np.zeros_like(u8)])
                    f8 = np.concatenate([f8, np.zeros_like(f8)])
                    buf = buf[used:]
                    continue
                break
            if flag == 1:
                raise RuntimeError(f"{day_str}: bad record length at chunk offset {used}")
            carry = bytes(buf[used:])
            total_bytes += len(chunk)
            if not chunk:
                break
    ids = f8[:k]
    np.savez(
        dst + ".part.npz",
        exch_ts=i8[:k, 0], local_ts=i8[:k, 1], price=i8[:k, 2].astype(np.int32), qty=i8[:k, 3].astype(np.int32),
        kind=u8[:k, 0], side=u8[:k, 1],
        id1=ids[:, 0].astype(np.int64), id2=ids[:, 1].astype(np.int64),
        token=token, stream=stream, seq_gaps=gaps,
    )
    os.replace(dst + ".part.npz", dst)
    return f"{day_str}: token={token} stream={stream} kept={k:,} seq_gaps={gaps} {total_bytes/1e9:.1f} GB in {time.time()-t0:.0f}s"


if __name__ == "__main__":
    days = sys.argv[1:] or [C.ddmmyyyy(d) for d in C.training_days()]
    workers = int(os.environ.get("WORKERS", "6"))
    with ProcessPoolExecutor(workers) as ex:
        for line in ex.map(decode_day, days):
            print(line, flush=True)
