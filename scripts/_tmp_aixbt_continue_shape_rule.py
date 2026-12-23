# -*- coding: utf-8 -*-
"""AIXBT 1/11 continue: shape → candidate rules → block CF on known hits.

Uses F_probe_bj01_aixbt_exit_aaveseed_screen.json (+ block_11) and 1m paths.
No full-window. keep_trades may be missing; entry_px from 1m at entry_bj.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
HOUR, MIN = 3_600_000, 60_000
SCREEN = json.loads(
    (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(encoding="utf-8")
)
BLOCK11 = json.loads(
    (FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json").read_text(encoding="utf-8")
)
OUT = FLOW / "F_probe_bj01_aixbt_continue_shape_rule.json"

SL = 0.10
TRAIL_ARM = 0.03
TRAIL_GAP = 0.005
MAX_AHEAD_H = 72


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def load_bars(ib, inst: str, t0: int, t1: int) -> dict[int, tuple]:
    by: dict[int, tuple] = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def entry_px_from_bars(by: dict[int, tuple], em: int) -> float | None:
    """First 1m open at/after entry minute with valid o."""
    tt = (em // MIN) * MIN
    for _ in range(5):
        got = by.get(tt)
        if got and got[0] > 0:
            return float(got[0])
        tt += MIN
    return None


def path_feats(by, entry: float, em: int, until_ms: int) -> dict:
    """Short-side path features from entry to until (inclusive bar)."""
    t0 = (em // MIN) * MIN
    end = (until_ms // MIN) * MIN
    peak_fav = 0.0
    dump = None  # first close adv>=1% hold<=15
    first3 = None
    first4 = None
    first5 = None
    reclaim = False
    # after first3: best ease (min close adv) while not reclaim
    ease_after3 = None
    ease_hold = None
    local_peak_after3 = None
    rebreak5 = None
    bounce_best = None  # max (local_peak - px) after dump
    tt = t0
    last_px = 0.0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        o, h, l, c = got
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        hold = (tt - t0) // MIN + 1
        peak_fav = max(peak_fav, fav)
        last_px = adv_c
        if c <= entry + 1e-15 and dump is not None:
            reclaim = True
        if dump is None and adv_c >= 0.01 - 1e-15 and hold <= 15:
            dump = hold
        if first3 is None and adv_c >= 0.03 - 1e-15:
            first3 = hold
            local_peak_after3 = adv_c
        if first4 is None and adv_c >= 0.04 - 1e-15:
            first4 = hold
        if first5 is None and adv_c >= 0.05 - 1e-15:
            first5 = hold
        if first3 is not None and not reclaim:
            if adv_c > local_peak_after3:
                local_peak_after3 = adv_c
            eased = local_peak_after3 - adv_c
            if bounce_best is None or eased > bounce_best:
                bounce_best = eased
            if eased >= 0.02 - 1e-15:
                if ease_after3 is None or adv_c < ease_after3:
                    ease_after3 = adv_c
                    ease_hold = hold
            if (
                ease_hold is not None
                and hold > ease_hold
                and adv_c >= 0.05 - 1e-15
                and rebreak5 is None
            ):
                rebreak5 = hold
        tt += MIN
    hold_end = (end - t0) // MIN + 1 if end >= t0 else 0
    return {
        "peak_fav": peak_fav,
        "dump": dump,
        "first3": first3,
        "first4": first4,
        "first5": first5,
        "reclaim": reclaim,
        "ease_hold": ease_hold,
        "ease_px": ease_after3,
        "rebreak5": rebreak5,
        "bounce_best": bounce_best,
        "last_px": last_px,
        "hold_end": hold_end,
        # seed peak wick ≈0.49–0.51% depending on fill vs 1m open → cap 0.6%
        "twophase": bool(
            dump is not None
            and dump >= 5
            and ease_hold is not None
            and rebreak5 is not None
            and not reclaim
            and peak_fav < 0.006
        ),
    }


def cf_continue(by, entry, from_ts, peak0) -> tuple[float, str, int]:
    """Short: return (px_ret signed good+, reason, exit_ts)."""
    peak = float(peak0)
    t0 = (int(from_ts) // MIN) * MIN + MIN
    end = t0 + MAX_AHEAD_H * HOUR
    tt = t0
    last_c, last_ts = entry, int(from_ts)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        o, h, l, c = got
        last_c, last_ts = c, tt
        fav = (entry - l) / entry
        adv = (h - entry) / entry
        rc = (entry - c) / entry  # short pnl fraction vs entry
        peak = max(peak, fav)
        if adv >= SL - 1e-15:
            if (o - entry) / entry >= SL - 1e-15:
                ret = (entry - o) / entry
            else:
                ret = -SL
            return ret, "sl", tt + 59_999
        if peak >= TRAIL_ARM - 1e-15:
            floor = peak - TRAIL_GAP
            if rc <= floor + 1e-15:
                return rc, "trail", tt + 59_999
        tt += MIN
    ret = (entry - last_c) / entry
    return ret, "timeout", last_ts + 59_999


def peak_before(by, entry, em, fire_bar) -> float:
    peak = 0.0
    tt = (em // MIN) * MIN
    while tt <= fire_bar:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            peak = max(peak, (entry - got[2]) / entry)
        tt += MIN
    return peak


def fire_candidates(by, entry, em, exit_ms, rule: str) -> list[int]:
    """Return list of fire bar ts (1m open) under rule, first only used later."""
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    dump = None
    reclaim = False
    first3 = None
    local_peak = None
    ease_hold = None
    fires = []
    tt = t0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        o, h, l, c = got
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        hold = (tt - t0) // MIN + 1
        peak_fav = max(peak_fav, fav)
        # 0.6%: seed wick≈0.49% on fill / ≈0.51% on 1m open
        if peak_fav >= 0.006 - 1e-15:
            return []  # cancel
        if c <= entry + 1e-15 and dump is not None:
            reclaim = True
            return []
        if dump is None and adv_c >= 0.01 - 1e-15 and 5 <= hold <= 15:
            dump = hold
        if dump is None:
            tt += MIN
            continue
        # fire thr 4.9%: seed hold88 close_adv≈4.98% on 1m open entry
        fire_adv = 0.049
        if rule == "tight_d5_f80_120":
            if 80 <= hold <= 120 and adv_c >= fire_adv - 1e-15:
                fires.append(tt)
                break
        elif rule == "twophase_rebreak":
            # 早段砸≥3% → 回撤(ease)≥2pp → 再破≥4.9%，且 hold∈[80,120]
            if first3 is None and adv_c >= 0.03 - 1e-15:
                first3 = hold
                local_peak = adv_c
            if first3 is not None:
                if adv_c > local_peak:
                    local_peak = adv_c
                if (local_peak - adv_c) >= 0.02 - 1e-15:
                    if ease_hold is None:
                        ease_hold = hold
                if (
                    ease_hold is not None
                    and hold > ease_hold
                    and adv_c >= fire_adv - 1e-15
                    and 80 <= hold <= 120
                ):
                    fires.append(tt)
                    break
        elif rule == "deep_sl_shape":
            if first3 is None and adv_c >= 0.03 - 1e-15:
                first3 = hold
                local_peak = adv_c
            bounce = 0.0
            if first3 is not None:
                if adv_c > local_peak:
                    local_peak = adv_c
                bounce = local_peak - adv_c
            if (
                80 <= hold <= 120
                and adv_c >= fire_adv - 1e-15
                and bounce >= 0.005 - 1e-15
            ):
                fires.append(tt)
                break
        elif rule == "seed_strict":
            # 种子对齐：dump[5,15] + 摸3%后至少ease 1pp + fire∈[80,100] adv≥4.9%
            if first3 is None and adv_c >= 0.03 - 1e-15:
                first3 = hold
                local_peak = adv_c
            if first3 is not None:
                if adv_c > local_peak:
                    local_peak = adv_c
                if (local_peak - adv_c) >= 0.01 - 1e-15:
                    if ease_hold is None:
                        ease_hold = hold
            if (
                ease_hold is not None
                and 80 <= hold <= 100
                and adv_c >= fire_adv - 1e-15
            ):
                fires.append(tt)
                break
        elif rule == "seed_ease2":
            # 同上但 ease≥2pp（砍 SNDK 类浅回撤）；fire∈[80,100]
            if first3 is None and adv_c >= 0.03 - 1e-15:
                first3 = hold
                local_peak = adv_c
            if first3 is not None:
                if adv_c > local_peak:
                    local_peak = adv_c
                if (local_peak - adv_c) >= 0.02 - 1e-15:
                    if ease_hold is None:
                        ease_hold = hold
            if (
                ease_hold is not None
                and 80 <= hold <= 100
                and adv_c >= fire_adv - 1e-15
            ):
                fires.append(tt)
                break
        tt += MIN
    return fires


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False

    # index block11 by lab+sym+fire_hold
    bmap = {
        (r["lab"], r["sym"], int(r["fire_hold_m"])): r for r in BLOCK11["rows"]
    }

    # Build path cache per hit (loose 38) — only those with dump>=5 for rule family
    hits = [
        h
        for h in SCREEN["all_hits"]
        if int(h.get("dump_hold_m") or 0) >= 5 and str(h.get("sym"))
    ]
    print(f"hits dump>=5: {len(hits)} / loose {SCREEN['n_aixbt_fire']}", flush=True)

    prepared = []
    for h in hits:
        inst = h["inst"]
        em = bj_ms(h["entry_bj"])
        exit_ms = bj_ms(h["exit_bj"])
        t1 = em + (MAX_AHEAD_H + 8) * HOUR
        by = load_bars(ib, inst, em, t1)
        entry = entry_px_from_bars(by, em)
        if entry is None or entry <= 0:
            print(f"  SKIP no entry_px {h['lab']} {h['sym']}", flush=True)
            continue
        base_pnl = float(h["base_pnl"])
        # scale: use base px if we can infer from path end; else margin-less compare via px_ret
        # For CF we need margin scale: recover from block11 if present else use |base|/|px| proxy
        fire_bar_old = bj_ms(h["aixbt_fire_bj"])
        fire_bar_old = (fire_bar_old // MIN) * MIN
        feats = path_feats(by, entry, em, min(exit_ms, fire_bar_old + MIN))
        # px_ret at actual base exit
        exit_bar = (exit_ms // MIN) * MIN
        got = by.get(exit_bar) or by.get(exit_bar - MIN)
        if got and got[0] > 0:
            base_px = (entry - got[3]) / entry  # short
        else:
            base_px = float(h.get("px_rc_pct") or 0) / 100.0 * -1.0  # rough
            # px_rc in screen is adverse close at fire for short; not base exit
            base_px = None
        prepared.append(
            {
                "h": h,
                "inst": inst,
                "em": em,
                "exit_ms": exit_ms,
                "entry": entry,
                "by": by,
                "base_pnl": base_pnl,
                "feats": feats,
            }
        )
        print(
            f"  prep {h['lab']} {h['sym']:10} dump={feats.get('dump')} "
            f"ease={feats.get('ease_hold')} rebr={feats.get('rebreak5')} "
            f"twophase={feats.get('twophase')} peak={feats['peak_fav']*100:.2f}%",
            flush=True,
        )

    rules = [
        "tight_d5_f80_120",
        "twophase_rebreak",
        "deep_sl_shape",
        "seed_strict",
        "seed_ease2",
    ]
    summary = {
        "note": (
            "2026-10-23 AIXBT continue: shape→rule candidates→block CF on dump>=5 "
            "loose hits (aave screen). Pass = seed AIXBT kept + n_miskill=0 + sumΔ>=0 "
            "(拦=fire close short pnl scaled; 不拦=CF SL10+trail)."
        ),
        "seed": {
            "sym": "AIXBT",
            "entry_bj": "2025-01-11 00:00:00",
            "shape": "short; peak_fav0.49%@2m; adv1%@8m; no reclaim; SL@105m",
        },
        "n_prepared": len(prepared),
        "by_rule": {},
    }

    for rule in rules:
        rows = []
        seed_kept = False
        for p in prepared:
            h = p["h"]
            fires = fire_candidates(
                p["by"], p["entry"], p["em"], p["exit_ms"], rule
            )
            if not fires:
                continue
            fire_bar = fires[0]
            hold = (fire_bar - (p["em"] // MIN) * MIN) // MIN + 1
            got = p["by"].get(fire_bar)
            if not got:
                continue
            c = got[3]
            # short block px_ret at fire close
            block_px = (p["entry"] - c) / p["entry"]
            peak0 = peak_before(p["by"], p["entry"], p["em"], fire_bar)
            noblock_px, noblock_reason, noblock_ts = cf_continue(
                p["by"], p["entry"], fire_bar, peak0
            )
            # scale to pnl using base_pnl / base_px if possible
            # Prefer block11 scale when same leg
            key = (h["lab"], h["sym"], int(h["fire_hold_m"]))
            b11 = bmap.get(key)
            if b11 and abs(float(b11.get("fire_ret_pct") or 0)) > 1e-9:
                # block11 fire_ret_pct is adverse % (negative pnl direction for short displayed as -4.4)
                # block_pnl / (fire_ret_pct/100) roughly scale if fire_ret is signed pnl px
                fr = float(b11["fire_ret_pct"]) / 100.0  # e.g. -0.044 = short pnl at fire
                # In block11 fire_ret_pct is negative for loss; our block_px is short pnl (+ if price down)
                # Their fire_ret_pct ≈ -adverse = block_px for short? AIXBT fire_ret -4.459, adverse ~4.46 → fire_ret = block_px
                scale = float(b11["block_pnl"]) / fr if abs(fr) > 1e-12 else abs(
                    float(h["base_pnl"])
                ) / 0.05
                # recompute with OUR fire
                block_pnl = scale * block_px
                noblock_pnl = scale * noblock_px
            else:
                # scale so |base| matches; use 5% notional if unknown
                scale = abs(float(h["base_pnl"])) / max(0.05, abs(block_px) + 1e-9)
                # better: margin ≈ |base_pnl| / |base reason px|; use unit margin=1 compare deltas in px
                block_pnl = block_px * 100.0  # % points as pseudo-pnl for ranking
                noblock_pnl = noblock_px * 100.0
                scale = 100.0
            delta = block_pnl - noblock_pnl
            if block_pnl > noblock_pnl + 1e-9:
                tag = "saved"
            elif noblock_pnl > block_pnl + 1e-9:
                tag = "miskill"
            else:
                tag = "tie"
            if h["sym"] == "AIXBT" and h["lab"] == "jan25":
                seed_kept = True
            rows.append(
                {
                    "lab": h["lab"],
                    "sym": h["sym"],
                    "fire_hold_m": int(hold),
                    "block_pnl": round(block_pnl, 2),
                    "noblock_pnl": round(noblock_pnl, 2),
                    "noblock_reason": noblock_reason,
                    "delta": round(delta, 2),
                    "tag": tag,
                    "base_reason": h.get("base_reason"),
                    "base_pnl": h.get("base_pnl"),
                    "scale": round(scale, 4),
                }
            )
            print(
                f"{rule:18} {h['lab']} {h['sym']:10} hold={hold:3} "
                f"拦={block_pnl:+7.1f} 不拦={noblock_pnl:+7.1f}({noblock_reason}) "
                f"Δ={delta:+7.1f} {tag}",
                flush=True,
            )

        sb = sum(r["block_pnl"] for r in rows)
        sn = sum(r["noblock_pnl"] for r in rows)
        summary["by_rule"][rule] = {
            "n": len(rows),
            "n_miskill": sum(1 for r in rows if r["tag"] == "miskill"),
            "n_saved": sum(1 for r in rows if r["tag"] == "saved"),
            "n_tie": sum(1 for r in rows if r["tag"] == "tie"),
            "sum_block": round(sb, 2),
            "sum_noblock": round(sn, 2),
            "sum_delta": round(sb - sn, 2),
            "seed_kept": seed_kept,
            "pass": bool(
                seed_kept
                and sum(1 for r in rows if r["tag"] == "miskill") == 0
                and (sb - sn) >= -1e-9
            ),
            "rows": rows,
        }
        s = summary["by_rule"][rule]
        print(
            f"--- {rule} n={s['n']} Δ={s['sum_delta']:+.1f} "
            f"mis={s['n_miskill']} saved={s['n_saved']} "
            f"seed={s['seed_kept']} PASS={s['pass']}",
            flush=True,
        )

    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {OUT}", flush=True)


if __name__ == "__main__":
    main()
