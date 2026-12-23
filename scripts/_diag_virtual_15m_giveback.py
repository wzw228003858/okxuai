# -*- coding: utf-8 -*-
"""VIRTUAL 2025-01-07 stacked shape on sleeve06 ake tapes.

Gates (AND):
  prior60/90 rip ≥5%, entry near window high (≤0.5% under),
  first 15m mfe in [1.5%,2.5%] + close ≤−0.3% + giveback ≥1.8pp,
  never arm (<3%) in 90m, after-15m best wick ≤+0.5%,
  optional: c30≤−1%, vs BTC lag, H0 close≤−1%.

Screen 15m then refine 1m+BTC. Local only, no HTTP.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_virtual_15m_giveback.json"
FLOW = ROOT / "runs" / "bt_flows"
BTC = "BTC-USDT-SWAP"


def _idx(ts: list[int], t_ms: int) -> int:
    lo, hi = 0, len(ts)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts[mid] + 59_999 < t_ms:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _load(inst: str, bar: str):
    raw = load_stored_candles(inst, bar) or []
    ts: list[int] = []
    ohlc: list[tuple[float, float, float, float]] = []
    by: dict[int, tuple[float, float, float, float]] = {}
    for r in raw:
        try:
            t = int(float(r[0]))
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        except Exception:
            continue
        ts.append(t)
        ohlc.append((o, h, l, c))
        by[t] = (o, h, l, c)
    return ts, ohlc, by


def _open_at(by: dict, t_ms: int) -> float | None:
    for dt in range(0, 3):
        b = by.get(t_ms - dt * 60_000)
        if b:
            return b[0]
    return None


def _feat(
    by1: dict,
    by_btc: dict,
    t0: int,
    entry: float,
    ts15: list[int],
    ohlc15: list,
) -> dict | None:
    # first 15m bar
    i = _idx(ts15, t0)
    if i >= len(ts15):
        return None
    if ts15[i] + 900_000 <= t0:
        i += 1
        if i >= len(ts15):
            return None
    _o, h15, l15, c15b = ohlc15[i]
    mfe15 = (h15 - entry) / entry
    mae15 = (l15 - entry) / entry
    c15 = (c15b - entry) / entry

    # pre-rips + near high
    pre = {}
    near = {}
    for mins in (30, 60, 90):
        t_pre = t0 - mins * 60_000
        o = _open_at(by1, t_pre)
        if o is None or o <= 0:
            pre[mins] = None
            near[mins] = None
            continue
        pre[mins] = (entry - o) / o
        hi = entry
        t = t_pre
        while t < t0:
            b = by1.get(t)
            if b:
                hi = max(hi, b[1])
            t += 60_000
        near[mins] = (hi - entry) / entry  # 0 = at high; small positive = under high

    # 1m path 90m
    mfe = 0.0
    mae = 0.0
    armed_min = None
    best_after15 = -9.0
    c30 = c60 = h0_close = None
    btc_gap30 = btc_gap60 = None
    b_entry = None
    be = by_btc.get(t0) or _open_at(by_btc, t0)
    if isinstance(be, tuple):
        b_entry = be[0]
    elif isinstance(be, float):
        b_entry = be

    for hold in range(0, 90):
        ts = t0 + hold * 60_000
        b = by1.get(ts)
        if not b:
            continue
        o, h, l, c = b
        fav = (h - entry) / entry
        adv = (l - entry) / entry
        mfe = max(mfe, fav)
        mae = min(mae, adv)
        if armed_min is None and mfe >= 0.03:
            armed_min = hold
        cret = (c - entry) / entry
        if hold == 29:
            c30 = cret
        if hold == 59:
            c60 = cret
        if hold == 59:  # approx H0 close for 00:00 entry; also store for any
            h0_close = cret
        if hold >= 15:
            best_after15 = max(best_after15, fav)
        if b_entry and hold in (29, 59):
            bb = by_btc.get(ts)
            if bb:
                br = (bb[3] - b_entry) / b_entry
                gap = cret - br
                if hold == 29:
                    btc_gap30 = gap
                else:
                    btc_gap60 = gap

    # H0 close: minute 59 close for hour-0 entries; for hour-1 use minute 59 from entry too (1h in)
    # also take 1H bar close if available via minute 59
    if c60 is not None:
        h0_close = c60  # first hour close vs entry for 0-point; for 1-point = 1h later

    return {
        "mfe15": mfe15,
        "mae15": mae15,
        "c15": c15,
        "giveback15": mfe15 - c15,
        "pre30": pre[30],
        "pre60": pre[60],
        "pre90": pre[90],
        "under_hi30": near[30],
        "under_hi60": near[60],
        "under_hi90": near[90],
        "mfe90": mfe,
        "mae90": mae,
        "armed_min": armed_min,
        "best_after15": None if best_after15 < -8 else best_after15,
        "c30": c30,
        "c60": c60,
        "h0_close": h0_close,
        "btc_gap30": btc_gap30,
        "btc_gap60": btc_gap60,
    }


def _cf(margin: float, ret: float | None, act: float) -> float:
    if margin > 0 and ret is not None:
        return margin * ret
    return act


def main() -> None:
    files = sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json"))
    trades: list[dict] = []
    for f in files:
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side") or "").lower() == "long"]
    print(f"longs={len(longs)} files={len(files)}", flush=True)

    print("load BTC 1m...", flush=True)
    _tsb, _ob, by_btc = _load(BTC, "1m")
    print(f"btc bars={len(by_btc)}", flush=True)

    by_inst: dict[str, list] = defaultdict(list)
    for t in longs:
        by_inst[str(t["inst"])].append(t)

    rows: list[dict] = []
    miss = 0
    for n, (inst, legs) in enumerate(sorted(by_inst.items()), 1):
        ts15, ohlc15, _ = _load(inst, "15m")
        ts1, ohlc1, by1 = _load(inst, "1m")
        if not ts15 or not by1:
            miss += len(legs)
            continue
        if n % 25 == 0:
            print(f"  {n}/{len(by_inst)} rows={len(rows)}", flush=True)
        for t in legs:
            entry = float(t["entry_px"])
            if entry <= 0:
                continue
            feat = _feat(by1, by_btc, int(t["entry_ts"]), entry, ts15, ohlc15)
            if feat is None:
                miss += 1
                continue
            rows.append(
                {
                    "sym": inst.split("-")[0],
                    "inst": inst,
                    "entry_bj": t.get("entry_bj"),
                    "entry_h": int(str(t.get("entry_bj") or "00:00")[11:13]),
                    "reason": str(t.get("reason") or ""),
                    "pnl": float(t["pnl"]),
                    "margin": float(t.get("margin") or 0),
                    "rank_ret": float(t.get("rank_ret") or 0),
                    **feat,
                }
            )
    print(f"rows={len(rows)} miss={miss}", flush=True)

    def g_pre(r):
        # 60 or 90m rip ≥5%
        return (r["pre60"] is not None and r["pre60"] >= 0.05) or (
            r["pre90"] is not None and r["pre90"] >= 0.05
        )

    def g_near_hi(r):
        # under high ≤0.5% on the window that ripped
        ok = False
        if r["pre60"] is not None and r["pre60"] >= 0.05 and r["under_hi60"] is not None:
            ok = ok or (0 <= r["under_hi60"] <= 0.005)
        if r["pre90"] is not None and r["pre90"] >= 0.05 and r["under_hi90"] is not None:
            ok = ok or (0 <= r["under_hi90"] <= 0.005)
        return ok

    def g_15m(r):
        return (
            0.015 <= r["mfe15"] <= 0.025
            and r["c15"] <= -0.003
            and r["giveback15"] >= 0.018
        )

    def g_noarm(r):
        return r["armed_min"] is None and (r["mfe90"] or 0) < 0.03

    def g_noreclaim(r):
        b = r["best_after15"]
        return b is not None and b <= 0.005

    def g_c30(r):
        return r["c30"] is not None and r["c30"] <= -0.01

    def g_btc60(r):
        return r["btc_gap60"] is not None and r["btc_gap60"] <= -0.015

    def g_hclose(r):
        return r["h0_close"] is not None and r["h0_close"] <= -0.01

    stacks = {
        "S1_15m_only": lambda r: g_15m(r),
        "S2_pre_near_15m": lambda r: g_pre(r) and g_near_hi(r) and g_15m(r),
        "S3_+noarm_noreclaim": lambda r: g_pre(r)
        and g_near_hi(r)
        and g_15m(r)
        and g_noarm(r)
        and g_noreclaim(r),
        "S4_+c30": lambda r: g_pre(r)
        and g_near_hi(r)
        and g_15m(r)
        and g_noarm(r)
        and g_noreclaim(r)
        and g_c30(r),
        "S5_+btc60": lambda r: g_pre(r)
        and g_near_hi(r)
        and g_15m(r)
        and g_noarm(r)
        and g_noreclaim(r)
        and g_c30(r)
        and g_btc60(r),
        "S6_full": lambda r: g_pre(r)
        and g_near_hi(r)
        and g_15m(r)
        and g_noarm(r)
        and g_noreclaim(r)
        and g_c30(r)
        and g_btc60(r)
        and g_hclose(r),
    }

    # exit ret: S1/S2 at c15; S3+ at c30 (wait for confirm)
    exit_key = {
        "S1_15m_only": "c15",
        "S2_pre_near_15m": "c15",
        "S3_+noarm_noreclaim": "c30",
        "S4_+c30": "c30",
        "S5_+btc60": "c30",
        "S6_full": "c30",
    }

    rules = {}
    for name, pred in stacks.items():
        hit = [r for r in rows if pred(r)]
        ek = exit_key[name]
        out_hits = []
        for r in hit:
            ret = r.get(ek)
            if ret is None:
                ret = r["c15"]
            cf = _cf(r["margin"], ret, r["pnl"])
            out_hits.append({**r, "cf": cf, "delta": cf - r["pnl"], "exit_ret": ret})
        trails = [r for r in out_hits if r["reason"] == "trail"]
        sls = [r for r in out_hits if r["reason"] == "sl"]
        rules[name] = {
            "n": len(out_hits),
            "delta": round(sum(r["delta"] for r in out_hits), 1),
            "act": round(sum(r["pnl"] for r in out_hits), 1),
            "cf": round(sum(r["cf"] for r in out_hits), 1),
            "n_trail": len(trails),
            "trail_delta": round(sum(r["delta"] for r in trails), 1),
            "trail_act": round(sum(r["pnl"] for r in trails), 1),
            "n_sl": len(sls),
            "sl_delta": round(sum(r["delta"] for r in sls), 1),
            "sl_act": round(sum(r["pnl"] for r in sls), 1),
            "by_reason": {},
            "hits": [],
        }
        by_r: dict[str, dict] = defaultdict(
            lambda: {"n": 0, "act": 0.0, "cf": 0.0, "delta": 0.0}
        )
        for r in out_hits:
            b = by_r[r["reason"]]
            b["n"] += 1
            b["act"] += r["pnl"]
            b["cf"] += r["cf"]
            b["delta"] += r["delta"]
        rules[name]["by_reason"] = {
            k: {
                "n": v["n"],
                "act": round(v["act"], 1),
                "cf": round(v["cf"], 1),
                "delta": round(v["delta"], 1),
            }
            for k, v in sorted(by_r.items(), key=lambda x: x[1]["delta"])
        }
        rules[name]["hits"] = [
            {
                "sym": r["sym"],
                "entry_bj": r["entry_bj"],
                "h": r["entry_h"],
                "reason": r["reason"],
                "act": round(r["pnl"], 1),
                "cf": round(r["cf"], 1),
                "delta": round(r["delta"], 1),
                "pre60": None if r["pre60"] is None else round(r["pre60"] * 100, 2),
                "pre90": None if r["pre90"] is None else round(r["pre90"] * 100, 2),
                "mfe15": round(r["mfe15"] * 100, 2),
                "c15": round(r["c15"] * 100, 2),
                "c30": None if r["c30"] is None else round(r["c30"] * 100, 2),
                "btc_gap60": None
                if r["btc_gap60"] is None
                else round(r["btc_gap60"] * 100, 2),
                "best_after15": None
                if r["best_after15"] is None
                else round(r["best_after15"] * 100, 2),
                "mfe90": round((r["mfe90"] or 0) * 100, 2),
                "rank": round(r["rank_ret"] * 100, 2),
            }
            for r in sorted(out_hits, key=lambda x: x["delta"])
        ]

    virt = [
        r
        for r in rows
        if r["sym"] == "VIRTUAL" and str(r["entry_bj"] or "").startswith("2025-01-07")
    ]

    payload = {
        "n_longs": len(longs),
        "n_rows": len(rows),
        "miss": miss,
        "gates": {
            "pre": "pre60≥5% or pre90≥5%",
            "near_hi": "under window high ≤0.5%",
            "15m": "mfe15∈[1.5,2.5]%, c15≤−0.3%, giveback≥1.8pp",
            "noarm": "mfe90<3%",
            "noreclaim": "best wick after 15m ≤+0.5%",
            "c30": "≤−1%",
            "btc60": "VIRTUAL−BTC ≤−1.5% at +60m",
            "hclose": "close at +60m ≤−1%",
        },
        "virtual_0107": [
            {
                k: (
                    round(r[k] * 100, 2)
                    if isinstance(r.get(k), float)
                    and k
                    not in ("pnl", "margin", "rank_ret", "entry_h")
                    and r[k] is not None
                    and abs(r[k]) < 2
                    else r.get(k)
                )
                for k in (
                    "entry_bj",
                    "reason",
                    "pnl",
                    "pre60",
                    "pre90",
                    "under_hi60",
                    "under_hi90",
                    "mfe15",
                    "c15",
                    "giveback15",
                    "c30",
                    "c60",
                    "mfe90",
                    "armed_min",
                    "best_after15",
                    "btc_gap30",
                    "btc_gap60",
                    "rank_ret",
                )
            }
            for r in virt
        ],
        "rules": rules,
        "note": "cf≈margin*exit_ret; S1/S2 exit c15; S3+ exit c30. Prefer stacks with trail n≈0.",
    }
    # fix virtual dump properly
    payload["virtual_0107"] = []
    for r in virt:
        payload["virtual_0107"].append(
            {
                "entry_bj": r["entry_bj"],
                "reason": r["reason"],
                "pnl": round(r["pnl"], 1),
                "pre60": None if r["pre60"] is None else round(r["pre60"] * 100, 2),
                "pre90": None if r["pre90"] is None else round(r["pre90"] * 100, 2),
                "under_hi60": None
                if r["under_hi60"] is None
                else round(r["under_hi60"] * 100, 2),
                "mfe15": round(r["mfe15"] * 100, 2),
                "c15": round(r["c15"] * 100, 2),
                "giveback15": round(r["giveback15"] * 100, 2),
                "c30": None if r["c30"] is None else round(r["c30"] * 100, 2),
                "mfe90": round((r["mfe90"] or 0) * 100, 2),
                "armed_min": r["armed_min"],
                "best_after15": None
                if r["best_after15"] is None
                else round(r["best_after15"] * 100, 2),
                "btc_gap60": None
                if r["btc_gap60"] is None
                else round(r["btc_gap60"] * 100, 2),
                "rank": round(r["rank_ret"] * 100, 2),
            }
        )

    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    for name, s in rules.items():
        print(
            f"{name}: n={s['n']} Δ={s['delta']} "
            f"trailΔ={s['trail_delta']}(n={s['n_trail']}) "
            f"slΔ={s['sl_delta']}(n={s['n_sl']})",
            flush=True,
        )
        for h in s["hits"][:20]:
            print(
                f"  {h['entry_bj']} h{h['h']} {h['sym']:10} {h['reason']:12} "
                f"act={h['act']:+.1f} cf={h['cf']:+.1f} Δ={h['delta']:+.1f} "
                f"pre60={h['pre60']} pre90={h['pre90']} "
                f"mfe15={h['mfe15']:+.2f} c15={h['c15']:+.2f} "
                f"c30={h['c30']} gap60={h['btc_gap60']} mfe90={h['mfe90']:+.2f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
