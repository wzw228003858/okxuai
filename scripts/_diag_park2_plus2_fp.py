# -*- coding: utf-8 -*-
"""Same-tape count. Down rule follows h60's window count, not a streak.

Kept: peak in [1%, 3%) inside 30m, still that high at 2h, ETH ≥ +1%.
Down: some 30 one-minute closes inside the 2h have ≥15 steps lower than the prior close.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_park2_plus2_fp.json"
HOUR = 3_600_000

FILES = {"jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json"}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab != "jan25":
        FILES[lab] = p


def _bars(rows):
    out = {}
    for r in rows:
        try:
            out[int(float(r[0]))] = (
                float(r[1]),
                float(r[2]),
                float(r[3]),
                float(r[4]),
            )
        except Exception:
            continue
    return out


def _close(bars, minute):
    for back in range(0, 3):
        g = bars.get(int(minute) - back * 60_000)
        if g and g[3] > 0:
            return g[3]
    return None


def _scan(bars, eth, entry, t0, t1):
    if t1 <= t0 + 2 * HOUR:
        return None
    t0m = (t0 // 60_000) * 60_000
    end = t0m + 2 * HOUR
    closes = []
    peak = mae = 0.0
    peak_ts = t0m
    tt = t0m
    while tt < end:
        g = bars.get(tt)
        if g and g[3] > 0 and tt + 59_999 >= t0:
            _o, h, l, c = g
            fav = h / entry - 1.0
            if fav > peak:
                peak, peak_ts = fav, tt
            mae = max(mae, (entry - l) / entry)
            closes.append(c)
        tt += 60_000
    if not closes:
        return None
    rc = closes[-1] / entry - 1.0
    best_down = 0
    for i in range(0, max(0, len(closes) - 29)):
        w = closes[i : i + 30]
        if len(w) < 30:
            break
        downs = sum(1 for j in range(1, 30) if w[j] < w[j - 1])
        if downs > best_down:
            best_down = downs
    last_o = last_hc = None
    tt = t0m - HOUR
    while tt < t0m:
        g = bars.get(tt)
        if g and g[3] > 0:
            if last_o is None:
                last_o = g[0]
            last_hc = g[3]
        tt += 60_000
    body = (last_hc / last_o - 1.0) if last_o and last_hc else None
    eth0 = _close(eth, t0m)
    eth1 = _close(eth, end - 60_000)
    eth2 = (eth1 / eth0 - 1.0) if eth0 and eth1 else None
    ok = (
        0.01 - 1e-15 <= peak < 0.03 - 1e-15
        and 0 <= peak_ts - t0m <= 30 * 60_000
        and eth2 is not None
        and eth2 >= 0.01 - 1e-15
        and best_down >= 15
    )
    return {
        "ok": ok,
        "peak": round(peak, 5),
        "rc": round(rc, 5),
        "gb": round(peak - rc, 5),
        "mae": round(mae, 5),
        "eth2": None if eth2 is None else round(eth2, 5),
        "body": None if body is None else round(body, 5),
        "max_down": best_down,
    }


def main() -> None:
    by_inst = defaultdict(list)
    n_long = 0
    for lab, path in FILES.items():
        for t in json.loads(path.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            row = dict(t)
            row["lab"] = lab
            by_inst[str(t["inst"])].append(row)
    eth = _bars(load_stored_candles("ETH-USDT-SWAP", "1m"))
    hits = []
    open2 = 0
    for inst, group in by_inst.items():
        bars = _bars(load_stored_candles(inst, "1m"))
        for t in group:
            entry = float(t.get("entry_px") or 0)
            if entry <= 0 or not bars:
                continue
            got = _scan(bars, eth, entry, int(t["entry_ts"]), int(t["exit_ts"]))
            if got is None:
                continue
            open2 += 1
            if not got["ok"]:
                continue
            hits.append(
                {
                    "lab": t["lab"],
                    "inst": inst.split("-")[0],
                    "entry": t.get("entry_bj"),
                    "reason": t.get("reason"),
                    "pnl": round(float(t.get("pnl") or 0), 1),
                    **{k: v for k, v in got.items() if k != "ok"},
                }
            )
    winners = [h for h in hits if h["pnl"] > 0]
    losers = [h for h in hits if h["pnl"] <= 0]
    summary = {
        "months": sorted(FILES),
        "n_long": n_long,
        "n_open_2h": open2,
        "n_hit": len(hits),
        "n_winner": len(winners),
        "winner_pnl": round(sum(h["pnl"] for h in winners), 1),
        "n_loser": len(losers),
        "loser_pnl": round(sum(h["pnl"] for h in losers), 1),
        "hits": sorted(hits, key=lambda h: h["pnl"]),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"long={n_long} open2h={open2} hit={len(hits)} "
        f"W={len(winners)} {summary['winner_pnl']} "
        f"L={len(losers)} {summary['loser_pnl']} months={len(FILES)}",
        flush=True,
    )
    for h in hits:
        print(
            f"  {h['inst']} {h['entry']} {h['reason']} {h['pnl']:+.1f} "
            f"body={h['body']} down={h['max_down']}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
