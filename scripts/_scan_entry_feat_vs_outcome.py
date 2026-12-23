#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Join F diag trades with entry-time features; contrast trail-win vs SL-lose.

Uses ledger carry diag dumps: F_trades_{A|C}_diag_{lab}.json
Only features knowable at entry_ts (no exit path).

Usage:
  set BT_SKIP_UNIVERSE_SYNC=1
  python scripts/_scan_entry_feat_vs_outcome.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

from retest_F_live_now import (  # noqa: E402
    board_open_nh,
    build_vol_prefix,
    load_panel_wide,
    _maps,
)
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
FLOW = ROOT / "runs" / "bt_flows"
MAJORS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")

BOOKS = {
    "A": ["mar", "apr", "may", "jun", "jul", "aug"],
    "C": ["apr", "may", "jun", "jul", "aug"],  # diag dumps present
}


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _load_1m_close(inst: str, cache: dict) -> dict[int, float]:
    if inst in cache:
        return cache[inst]
    rows = load_stored_candles(inst, "1m") or []
    mp: dict[int, float] = {}
    for r in rows:
        try:
            mp[int(float(r[0]))] = float(r[4])
        except Exception:
            continue
    cache[inst] = mp
    return mp


def _px_1m_at_or_before(mp: dict[int, float], ts: int, *, lookback_ms: int) -> float | None:
    """Last 1m close with open <= ts and >= ts-lookback."""
    floor = ts - lookback_ms
    best = None
    best_ts = None
    # snap to minute
    t = (ts // 60_000) * 60_000
    for _ in range(lookback_ms // 60_000 + 2):
        if t < floor:
            break
        px = mp.get(t)
        if px and px > 0:
            if best_ts is None or t > best_ts:
                best_ts = t
                best = px
            break
        t -= 60_000
    return best


def _label(tr: dict) -> str | None:
    reason = str(tr.get("reason") or "")
    pnl = float(tr.get("pnl") or 0)
    if reason.startswith("trail") or reason == "trail":
        return "trail" if pnl > 0 else "trail_loss"
    if reason == "sl" or reason.startswith("sl"):
        return "sl"
    if "major_flat" in reason:
        return "major_flat"
    if "div_exit" in reason:
        return "div_exit"
    if "carry" in reason:
        return "carry"
    return "other"


def _enrich(
    tr: dict,
    maps: dict,
    vol_idx,
    m1_cache: dict,
    board_cache: dict,
) -> dict | None:
    ets = int(tr.get("entry_ts") or 0)
    inst = str(tr.get("inst") or "")
    if ets <= 0 or not inst:
        return None
    hts = (ets // HOUR_MS) * HOUR_MS
    min_into = (ets - hts) / 60_000.0
    side = str(tr.get("side") or "")
    want_down = side == "short"

    row = (maps.get(inst) or {}).get(hts)
    if not row:
        return None
    try:
        fo = float(row[1])
        # prior completed 1H
        prior = (maps.get(inst) or {}).get(hts - HOUR_MS)
    except Exception:
        return None
    if fo <= 0:
        return None

    # board at hour open
    if hts not in board_cache:
        board_cache[hts] = board_open_nh(
            maps,
            hts,
            min_board_vol=2e6,
            liquid_n=250,
            vol_idx=vol_idx,
            rank_h=6,
        )
    board = board_cache[hts]
    rets = board.get("rets") or {}
    vols = board.get("vols") or {}
    if inst not in rets:
        # still keep with rank=None
        board_rr = float(tr.get("rank_ret") or 0)
        board_rank = None
        board_vol = float(vols.get(inst) or 0)
    else:
        board_rr = float(rets[inst])
        ranked = sorted(rets.items(), key=lambda x: float(x[1]))
        if want_down:
            board_rank = next(
                (i for i, (x, _) in enumerate(ranked[:30], 1) if x == inst), None
            )
        else:
            longs = list(reversed(ranked[-30:]))
            board_rank = next(
                (i for i, (x, _) in enumerate(longs, 1) if x == inst), None
            )
        board_vol = float(vols.get(inst) or 0)

    prior_aligned = None
    prior_abs = None
    if prior:
        try:
            po, pc = float(prior[1]), float(prior[4])
            if po > 0:
                ph = pc / po - 1.0
                prior_abs = abs(ph)
                prior_aligned = (ph < 0) if want_down else (ph > 0)
        except Exception:
            pass

    # entry vs hour open (already moved)
    entry_px = float(tr.get("entry_px") or 0)
    from_open = None
    if entry_px > 0:
        from_open = entry_px / fo - 1.0
    # follow so far: short wants down from open
    followed_so_far = None
    if from_open is not None:
        followed_so_far = (from_open < 0) if want_down else (from_open > 0)

    # last closed 1m vs 5m/15m ago (path before entry)
    mp = _load_1m_close(inst, m1_cache)
    px_now = _px_1m_at_or_before(mp, ets, lookback_ms=3 * 60_000)
    px_5 = _px_1m_at_or_before(mp, ets - 5 * 60_000, lookback_ms=3 * 60_000)
    px_15 = _px_1m_at_or_before(mp, ets - 15 * 60_000, lookback_ms=5 * 60_000)
    ret_5m = (px_now / px_5 - 1.0) if px_now and px_5 else None
    ret_15m = (px_now / px_15 - 1.0) if px_now and px_15 else None
    mom_aligned = None
    if ret_5m is not None:
        mom_aligned = (ret_5m < 0) if want_down else (ret_5m > 0)

    # vs BTC last 5m (relative)
    btc_mp = _load_1m_close("BTC-USDT-SWAP", m1_cache)
    b_now = _px_1m_at_or_before(btc_mp, ets, lookback_ms=3 * 60_000)
    b_5 = _px_1m_at_or_before(btc_mp, ets - 5 * 60_000, lookback_ms=3 * 60_000)
    btc_5 = (b_now / b_5 - 1.0) if b_now and b_5 else None
    lead_5 = None
    if ret_5m is not None and btc_5 is not None:
        # short: want coin weaker than btc (more negative)
        lead_5 = (ret_5m - btc_5) if not want_down else (btc_5 - ret_5m)

    # majors day ret already on trade
    btc_d = tr.get("btc_day_ret")
    eth_d = tr.get("eth_day_ret")
    sol_d = tr.get("sol_day_ret")
    maj_mean = None
    majs = [float(x) for x in (btc_d, eth_d, sol_d) if x is not None]
    if majs:
        maj_mean = sum(majs) / len(majs)
    maj_aligned = None
    if maj_mean is not None:
        maj_aligned = (maj_mean < 0) if want_down else (maj_mean > 0)

    lab = _label(tr)
    return {
        "book": tr.get("_book"),
        "lab": tr.get("_lab"),
        "inst": inst,
        "side": side,
        "reason": tr.get("reason"),
        "regime": tr.get("regime"),
        "label": lab,
        "pnl": float(tr.get("pnl") or 0),
        "hold_h": float(tr.get("hold_h") or 0),
        "min_into": min_into,
        "board_rank": board_rank,
        "board_rr": board_rr,
        "abs_rr": abs(board_rr),
        "board_vol": board_vol,
        "prior_aligned": prior_aligned,
        "prior_abs": prior_abs,
        "from_open": from_open,
        "abs_from_open": abs(from_open) if from_open is not None else None,
        "followed_so_far": followed_so_far,
        "ret_5m": ret_5m,
        "ret_15m": ret_15m,
        "mom_aligned": mom_aligned,
        "lead_5": lead_5,
        "maj_mean": maj_mean,
        "maj_aligned": maj_aligned,
        "btc_day": float(btc_d) if btc_d is not None else None,
    }


def _contrast(rows: list[dict], tag: str) -> None:
    trail = [r for r in rows if r["label"] == "trail"]
    sl = [r for r in rows if r["label"] == "sl"]
    print(f"\n=== {tag} n={len(rows)} trail={len(trail)} sl={len(sl)} ===", flush=True)
    if len(trail) < 30 or len(sl) < 30:
        print("  skip (thin)", flush=True)
        return

    def show_cont(name, key):
        tv = [float(r[key]) for r in trail if r.get(key) is not None]
        sv = [float(r[key]) for r in sl if r.get(key) is not None]
        if len(tv) < 20 or len(sv) < 20:
            return
        mt, ms = _mean(tv), _mean(sv)
        print(
            f"  {name}: trail={mt:.4f} sl={ms:.4f} Δ={mt-ms:+.4f} "
            f"(nT={len(tv)} nS={len(sv)})",
            flush=True,
        )

    show_cont("min_into_h", "min_into")
    show_cont("|board_rr|", "abs_rr")
    show_cont("board_rank", "board_rank")
    show_cont("|from_open|", "abs_from_open")
    show_cont("lead_vs_btc5m", "lead_5")
    show_cont("maj_day_mean", "maj_mean")
    show_cont("hold_h", "hold_h")
    show_cont("pnl", "pnl")

    def rate(arr, pred):
        xs = [r for r in arr if pred(r) is not None]
        # pred returns bool or None if missing
        ok = [r for r in arr if pred(r) is True]
        bad = [r for r in arr if pred(r) is False]
        return ok, bad

    # binary feats: P(trail) among feat vs not; also composition in trail vs sl
    both = trail + sl
    for name, pred in [
        ("followed_so_far", lambda r: r.get("followed_so_far")),
        ("mom5_aligned", lambda r: r.get("mom_aligned")),
        ("prior_aligned", lambda r: r.get("prior_aligned")),
        ("maj_aligned", lambda r: r.get("maj_aligned")),
        ("open_fill(<2m)", lambda r: True if r["min_into"] < 2 else False),
        ("late_fill(>=20m)", lambda r: True if r["min_into"] >= 20 else False),
        ("head_rank<=2", lambda r: True if r.get("board_rank") is not None and r["board_rank"] <= 2 else (False if r.get("board_rank") is not None else None)),
        ("tail_rank>=10", lambda r: True if r.get("board_rank") is not None and r["board_rank"] >= 10 else (False if r.get("board_rank") is not None else None)),
        ("|rr|>=5%", lambda r: True if r["abs_rr"] >= 0.05 else False),
        ("|rr|<2%", lambda r: True if r["abs_rr"] < 0.02 else False),
        ("lead5>0.5%", lambda r: True if r.get("lead_5") is not None and r["lead_5"] > 0.005 else (False if r.get("lead_5") is not None else None)),
        ("lead5<-0.5%", lambda r: True if r.get("lead_5") is not None and r["lead_5"] < -0.005 else (False if r.get("lead_5") is not None else None)),
        ("|from_open|>=1%", lambda r: True if r.get("abs_from_open") is not None and r["abs_from_open"] >= 0.01 else (False if r.get("abs_from_open") is not None else None)),
        ("regime_ugl", lambda r: True if "ugl" in str(r.get("regime") or "") else False),
        ("side_short", lambda r: True if r["side"] == "short" else False),
    ]:
        feat = [r for r in both if pred(r) is True]
        notf = [r for r in both if pred(r) is False]
        if len(feat) < 40 or len(notf) < 40:
            continue
        pt = sum(1 for r in feat if r["label"] == "trail") / len(feat)
        pn = sum(1 for r in notf if r["label"] == "trail") / len(notf)
        # among trail/sl, share with feat
        st = sum(1 for r in trail if pred(r) is True) / len(trail)
        ss = sum(1 for r in sl if pred(r) is True) / len(sl)
        print(
            f"  {name}: P(trail|feat)={pt*100:.1f}% vs {pn*100:.1f}% Δ{(pt-pn)*100:+.1f}pp "
            f"nF={len(feat)} | inTrail {st*100:.0f}% inSL {ss*100:.0f}%",
            flush=True,
        )

    # crude knife sims: skip if feat → remaining trail rate & pnl sum
    print("  -- skip-if knives (trail vs sl pool only) --", flush=True)
    base_pnl = sum(r["pnl"] for r in both)
    base_n = len(both)
    for name, skip_pred in [
        ("skip !followed_so_far", lambda r: r.get("followed_so_far") is False),
        ("skip !mom5_aligned", lambda r: r.get("mom_aligned") is False),
        ("skip open_fill<2m", lambda r: r["min_into"] < 2),
        ("skip late>=20m", lambda r: r["min_into"] >= 20),
        ("skip head<=2", lambda r: r.get("board_rank") is not None and r["board_rank"] <= 2),
        ("skip |rr|>=8%", lambda r: r["abs_rr"] >= 0.08),
        ("skip lead5<-0.5%", lambda r: r.get("lead_5") is not None and r["lead_5"] < -0.005),
        ("skip !maj_aligned", lambda r: r.get("maj_aligned") is False),
        ("skip chased |from_open|>=2%", lambda r: r.get("abs_from_open") is not None and r["abs_from_open"] >= 0.02 and r.get("followed_so_far") is True),
    ]:
        kept = [r for r in both if not skip_pred(r)]
        dropped = [r for r in both if skip_pred(r)]
        if len(dropped) < 20 or len(kept) < 40:
            continue
        kp = sum(r["pnl"] for r in kept)
        dp = sum(r["pnl"] for r in dropped)
        kt = sum(1 for r in kept if r["label"] == "trail") / max(1, sum(1 for r in kept if r["label"] in ("trail", "sl")))
        print(
            f"  {name}: drop n={len(dropped)} pnl_drop={dp:+.1f} | "
            f"kept n={len(kept)} pnl={kp:+.1f} (base {base_pnl:+.1f} Δ{kp-base_pnl:+.1f}) "
            f"P(trail|kept)={kt*100:.1f}%",
            flush=True,
        )


def main() -> int:
    t0 = time.time()
    print("loading panel…", flush=True)
    panel = load_panel_wide()
    maps = _maps(panel)
    vol_idx = build_vol_prefix(maps)
    print(f"panel={len(panel)} sec={time.time()-t0:.1f}", flush=True)

    trades: list[dict] = []
    for book, labs in BOOKS.items():
        for lab in labs:
            path = FLOW / f"F_trades_{book}_diag_{lab}26.json"
            if not path.exists():
                print(f"miss {path.name}", flush=True)
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                continue
            for tr in raw:
                tr = dict(tr)
                tr["_book"] = book
                tr["_lab"] = lab
                trades.append(tr)
            print(f"loaded {path.name} n={len(raw)}", flush=True)

    m1_cache: dict = {}
    board_cache: dict = {}
    rows: list[dict] = []
    for i, tr in enumerate(trades):
        if i and i % 200 == 0:
            print(f"  enrich {i}/{len(trades)}", flush=True)
        e = _enrich(tr, maps, vol_idx, m1_cache, board_cache)
        if e:
            rows.append(e)
    print(f"enriched {len(rows)}/{len(trades)}", flush=True)

    # reason mix
    by_lab = defaultdict(int)
    for r in rows:
        by_lab[r["label"] or "?"] += 1
    print("labels", dict(by_lab), flush=True)

    out = FLOW / "F_entry_feat_vs_outcome.json"
    out.write_text(json.dumps({"n": len(rows), "rows": rows}, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {out}", flush=True)

    _contrast(rows, "ALL A+C")
    _contrast([r for r in rows if r["book"] == "A"], "A only")
    _contrast([r for r in rows if r["book"] == "C"], "C only")
    for lab in ["mar", "apr", "may", "jun", "jul", "aug"]:
        sub = [r for r in rows if r["lab"] == lab]
        if len(sub) >= 80:
            _contrast(sub, f"month {lab}")

    # side split
    _contrast([r for r in rows if r["side"] == "short"], "SHORT only")
    _contrast([r for r in rows if r["side"] == "long"], "LONG only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
