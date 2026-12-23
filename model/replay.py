"""Step 2: rebuild RELIANCE's full order book from each day's messages and extract
everything the three models need. Continuous session only (09:15-15:15 IST,
exchange time). Output: data/features/<DD_MM_YYYY>.npz

Book rules (NSE MTBT): N adds at the back of its level; M re-prices / changes
quantity (unknown id = new order); X removes by id; T reduces the buy and sell
orders by the traded quantity (id 0 = market order or auction, skipped).

Events (times in seconds from 09:15:00):
  buy / sell  one event per aggressive order: an N, or an M that re-prices, whose
              price reaches the opposite best of an uncrossed book (marketable limit), or a run of trades whose buy (sell)
              order id is 0 at one timestamp (a market order, never broadcast as N)
  cancel      every X of a resting order
  bbo         every N/M/X that changes the best bid or ask (price or quantity):
              what the strategy's on_market_event would see with Depth::Bbo
  book        every N/M/X

Queue samples: every passive N (not marketable on arrival) at time of entry:
  q = visible quantity already resting at its price on its side (all ahead of it, FIFO)
  Q = q + its own quantity
  outcome 0 = first event is a trade (any fill, partial counts), 1 = cancelled,
          2 = censored (lost priority: re-priced or quantity raised, other than an
              iceberg slice that trades straight away), 3 = still resting at 15:15
"""
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from numba import njit, types
from numba.typed import Dict

import common as C

N_, M_, X_, T_ = ord("N"), ord("M"), ord("X"), ord("T")
B_ = ord("B")


@njit(cache=True)
def _replay(kind, side, id1, id2, price, qty, tod, tick, s0, s1):
    n = len(kind)
    pmax = 1
    for i in range(n):
        if price[i] > pmax:
            pmax = price[i]
    L = pmax // tick + 2
    bidq = np.zeros(L, np.int64)
    askq = np.zeros(L, np.int64)
    bb = -1  # best bid index
    ba = L   # best ask index

    slot_of = Dict.empty(key_type=types.int64, value_type=types.int64)
    cap = n + 1
    o_side = np.zeros(cap, np.int8)   # 1 buy, -1 sell
    o_px = np.zeros(cap, np.int64)    # ladder index
    o_qty = np.zeros(cap, np.int64)
    o_samp = np.full(cap, -1, np.int64)
    nslot = 0

    # outputs
    ev_t = np.zeros(3 * n, np.float64)
    ev_k = np.zeros(3 * n, np.int8)  # 0 buy, 1 sell, 2 cancel, 3 bbo, 4 book
    ne = 0
    q_q = np.zeros(n, np.int64); q_Q = np.zeros(n, np.int64); q_side = np.zeros(n, np.int8)
    q_dist = np.zeros(n, np.int64); q_spread = np.zeros(n, np.int64)
    q_t = np.zeros(n, np.float64); q_out = np.full(n, 3, np.int8); q_tout = np.full(n, (s1 - s0) / 1e9, np.float64)
    nq = 0
    a_side = np.zeros(n, np.int8); a_mid = np.zeros(n, np.float64); a_worst = np.zeros(n, np.int64); a_t = np.zeros(n, np.float64)
    na = 0
    agg_of = Dict.empty(key_type=types.int64, value_type=types.int64)
    m_t = np.zeros(n, np.float64); m_mid = np.zeros(n, np.float64)
    nm = 0
    pending_up = -1     # order id whose same-price quantity rise awaits the next message
    mkt_ts = -1         # timestamp of the current market-order trade run
    mkt_side = 0
    mkt_ev = -1

    for i in range(n):
        t = tod[i]
        if t >= s1:
            break
        live = t >= s0
        ts = (t - s0) / 1e9
        k = kind[i]
        pbb, pba = bb, ba
        pbq = bidq[bb] if bb >= 0 else 0
        paq = askq[ba] if ba < L else 0

        # iceberg slice: a same-price quantity rise keeps its outcome only if the next message trades it
        if pending_up >= 0:
            keep = (k == T_ and (id1[i] == pending_up or id2[i] == pending_up)) or k == M_
            if not keep:
                if pending_up in slot_of:
                    s = slot_of[pending_up]
                    j = o_samp[s]
                    if j >= 0 and q_out[j] == 3:
                        q_out[j] = 2
                        q_tout[j] = ts
                pending_up = -1
            elif k == T_:
                pending_up = -1

        if k == N_ or k == M_:
            oid = id1[i]
            sd = 1 if side[i] == B_ else -1
            if price[i] <= 0 or qty[i] <= 0:
                continue
            px = price[i] // tick
            is_mod = k == M_ and oid in slot_of
            # Aggressive only from an uncrossed book, and a modify only if it re-prices:
            # same-price modifies inside a sweep are iceberg slices being revealed.
            crosses = (sd == 1 and ba < L and px >= ba) or (sd == -1 and bb >= 0 and px <= bb)
            repriced = (not is_mod) or o_px[slot_of[oid]] != px
            marketable = crosses and repriced and pbb >= 0 and pba < L and pbb < pba
            samp = -1
            if is_mod:
                s = slot_of[oid]
                same_px = o_px[s] == px
                up = qty[i] > o_qty[s]
                j = o_samp[s]
                if j >= 0 and q_out[j] == 3:
                    if same_px and up:
                        pending_up = oid
                    elif not same_px:
                        q_out[j] = 2
                        q_tout[j] = ts
                samp = o_samp[s]
                # remove old image
                if o_side[s] == 1:
                    bidq[o_px[s]] -= o_qty[s]
                else:
                    askq[o_px[s]] -= o_qty[s]
            else:
                s = nslot
                nslot += 1
                slot_of[oid] = s
            # aggressor event
            if live and marketable:
                ev_t[ne] = ts; ev_k[ne] = 0 if sd == 1 else 1; ne += 1
                if pbb >= 0 and pba < L and pbb < pba:
                    a_side[na] = sd; a_mid[na] = (pbb + pba) * 0.5 * tick; a_worst[na] = 0; a_t[na] = ts
                    agg_of[oid] = na
                    na += 1
            # queue sample for a new passive order
            if live and (not is_mod) and (not crosses) and pbb >= 0 and pba < L and pbb < pba:
                ahead = bidq[px] if sd == 1 else askq[px]
                q_q[nq] = ahead; q_Q[nq] = ahead + qty[i]; q_side[nq] = sd
                q_dist[nq] = (px - pbb) if sd == 1 else (pba - px)
                q_spread[nq] = pba - pbb
                q_t[nq] = ts
                samp = nq
                nq += 1
            o_side[s] = sd; o_px[s] = px; o_qty[s] = qty[i]; o_samp[s] = samp
            if sd == 1:
                bidq[px] += qty[i]
                if px > bb:
                    bb = px
            else:
                askq[px] += qty[i]
                if px < ba:
                    ba = px
        elif k == X_:
            oid = id1[i]
            if oid in slot_of:
                s = slot_of[oid]
                slot_of.pop(oid)
                j = o_samp[s]
                if j >= 0 and q_out[j] == 3:
                    q_out[j] = 1
                    q_tout[j] = ts
                if o_side[s] == 1:
                    bidq[o_px[s]] -= o_qty[s]
                else:
                    askq[o_px[s]] -= o_qty[s]
                if live:
                    ev_t[ne] = ts; ev_k[ne] = 2; ne += 1
        elif k == T_:
            for leg in range(2):
                oid = id1[i] if leg == 0 else id2[i]
                if oid <= 0:
                    continue
                if oid in agg_of:
                    a = agg_of[oid]
                    p = price[i] // tick
                    if a_worst[a] == 0 or (a_side[a] == 1 and p > a_worst[a]) or (a_side[a] == -1 and p < a_worst[a]):
                        a_worst[a] = p
                if oid in slot_of:
                    s = slot_of[oid]
                    j = o_samp[s]
                    if j >= 0 and q_out[j] == 3:
                        q_out[j] = 0
                        q_tout[j] = ts
                    take = min(qty[i], o_qty[s])
                    if o_side[s] == 1:
                        bidq[o_px[s]] -= take
                    else:
                        askq[o_px[s]] -= take
                    o_qty[s] -= take
                    if o_qty[s] <= 0:
                        slot_of.pop(oid)
            # market orders: one side's id is 0 (never broadcast as N)
            if live:
                ms = 1 if (id1[i] == 0 and id2[i] > 0) else (-1 if (id2[i] == 0 and id1[i] > 0) else 0)
                if ms != 0:
                    if not (t == mkt_ts and ms == mkt_side):
                        ev_t[ne] = ts; ev_k[ne] = 0 if ms == 1 else 1; ne += 1
                        if pbb >= 0 and pba < L and pbb < pba:
                            a_side[na] = ms; a_mid[na] = (pbb + pba) * 0.5 * tick; a_worst[na] = price[i] // tick; a_t[na] = ts
                            mkt_ev = na
                            na += 1
                        else:
                            mkt_ev = -1
                        mkt_ts = t; mkt_side = ms
                    elif mkt_ev >= 0:
                        p = price[i] // tick
                        if (ms == 1 and p > a_worst[mkt_ev]) or (ms == -1 and p < a_worst[mkt_ev]):
                            a_worst[mkt_ev] = p
        # restore best pointers
        while bb >= 0 and bidq[bb] <= 0:
            bb -= 1
        while ba < L and askq[ba] <= 0:
            ba += 1
        if live:
            nbq = bidq[bb] if bb >= 0 else 0
            naq = askq[ba] if ba < L else 0
            changed = bb != pbb or ba != pba or nbq != pbq or naq != paq
            if k == N_ or k == M_ or k == X_:
                ev_t[ne] = ts; ev_k[ne] = 4; ne += 1
                if changed:
                    ev_t[ne] = ts; ev_k[ne] = 3; ne += 1
            if changed and bb >= 0 and ba < L and bb < ba:
                m_t[nm] = ts; m_mid[nm] = (bb + ba) * 0.5 * tick; nm += 1
    return (ev_t[:ne], ev_k[:ne], q_q[:nq], q_Q[:nq], q_side[:nq], q_dist[:nq], q_spread[:nq], q_t[:nq], q_out[:nq], q_tout[:nq],
            a_side[:na], a_mid[:na], a_worst[:na] * tick, a_t[:na], m_t[:nm], m_mid[:nm])


def replay_day(day_str, tick=10):
    src = os.path.join(C.MSGS, f"{day_str}.npz")
    dst = os.path.join(C.FEATURES, f"{day_str}.npz")
    z = np.load(src)
    tod = z["exch_ts"] % C.DAY_NS
    out = _replay(z["kind"], z["side"], z["id1"], z["id2"], z["price"].astype(np.int64), z["qty"].astype(np.int64), tod,
                  tick, C.SESSION_START_NS, C.SESSION_END_NS)
    names = ["ev_t", "ev_k", "q_q", "q_Q", "q_side", "q_dist", "q_spread", "q_t", "q_out", "q_tout",
             "a_side", "a_mid", "a_worst", "a_t", "m_t", "m_mid"]
    d = dict(zip(names, out))
    np.savez_compressed(dst, tick=tick, **d)
    ek = d["ev_k"]
    cnt = {nm: int((ek == i).sum()) for i, nm in enumerate(["buy", "sell", "cancel", "bbo", "book"])}
    oc = np.bincount(d["q_out"], minlength=4)
    return f"{day_str}: events {cnt} | queue samples {len(d['q_q']):,} fill={oc[0]:,} cancel={oc[1]:,} censored={oc[2]:,} open={oc[3]:,} | agg {len(d['a_t']):,} | mids {len(d['m_t']):,}"


if __name__ == "__main__":
    days = sys.argv[1:] or sorted(f[:-4] for f in os.listdir(C.MSGS) if f.endswith(".npz") and ".part" not in f)
    with ProcessPoolExecutor(int(os.environ.get("WORKERS", "8"))) as ex:
        for line in ex.map(replay_day, days):
            print(line, flush=True)
