# -*- coding: utf-8 -*-
"""After aave keep_trades exist: full-book aixbt h60deep_v2 + loose h60 block CF.

Reads F_trades_A_bj01_sm_slv06_aave_{lab}.json for jan25–sep26.
Gate: n_fire>=5, miskill_rate<=20%, seed kept (aixbt).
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
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
OUT_AIXBT = FLOW / "F_probe_bj01_aixbt_h60deep_v2_fullbook.json"
OUT_H60 = FLOW / "F_probe_bj01_h60_loose_aave_block_vs_base.json"

SL, TRAIL_ARM, TRAIL_GAP = 0.10, 0.03, 0.005
MAX_AHEAD_H = 72
# aixbt h60deep_v2
PEAK_CAP, FIRE_ADV, H60_MIN = 0.006, 0.049, 0.035
DUMP1_LO, DUMP1_HI, FIRE_LO, FIRE_HI = 5, 15, 80, 150


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp()
        * 1000
    )


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def load_bars(ib, inst, t0, t1):
    by = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = tuple(float(x) for x in r[1:5])
            except Exception:
                pass
        href += HOUR
    return by


def cf_continue(by, entry, side, from_ts, peak0):
    is_long = side == "long"
    peak = float(peak0)
    t0 = (int(from_ts) // MIN) * MIN + MIN
    end = t0 + MAX_AHEAD_H * HOUR
    tt, last_c, last_ts = t0, entry, int(from_ts)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        o, h, l, c = got
        last_c, last_ts = c, tt
        if is_long:
            fav = (h - entry) / entry
            adv = (entry - l) / entry
            rc = (c - entry) / entry
            peak = max(peak, fav)
            if adv >= SL - 1e-15:
                ret = (o - entry) / entry if (entry - o) / entry >= SL - 1e-15 else -SL
                return ret, "sl", tt + 59_999
            if peak >= TRAIL_ARM - 1e-15 and rc <= peak - TRAIL_GAP + 1e-15:
                return rc, "trail", tt + 59_999
        else:
            fav = (entry - l) / entry
            adv = (h - entry) / entry
            rc = (entry - c) / entry
            peak = max(peak, fav)
            if adv >= SL - 1e-15:
                ret = (entry - o) / entry if (o - entry) / entry >= SL - 1e-15 else -SL
                return ret, "sl", tt + 59_999
            if peak >= TRAIL_ARM - 1e-15 and rc <= peak - TRAIL_GAP + 1e-15:
                return rc, "trail", tt + 59_999
        tt += MIN
    if is_long:
        return (last_c - entry) / entry, "timeout", last_ts + 59_999
    return (entry - last_c) / entry, "timeout", last_ts + 59_999


def peak_before(by, entry, side, em, fire_bar):
    is_long = side == "long"
    peak, tt = 0.0, (em // MIN) * MIN
    while tt <= fire_bar:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            if is_long:
                peak = max(peak, (got[1] - entry) / entry)
            else:
                peak = max(peak, (entry - got[2]) / entry)
        tt += MIN
    return peak


def try_aixbt_fire(by, entry, em, exit_ms):
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    dump1 = None
    max_adv_h60 = 0.0
    tt = t0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        _o, h, l, c = got
        hold = (tt - t0) // MIN + 1
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        peak_fav = max(peak_fav, fav)
        if peak_fav >= PEAK_CAP - 1e-15:
            return None
        if dump1 is not None and c <= entry + 1e-15:
            return None
        if dump1 is None and adv_c >= 0.01 - 1e-15:
            if hold < DUMP1_LO:
                return None
            if hold <= DUMP1_HI:
                dump1 = hold
            else:
                return None
        if hold <= 60:
            max_adv_h60 = max(max_adv_h60, adv_c)
        if dump1 is None:
            tt += MIN
            continue
        if hold < FIRE_LO:
            tt += MIN
            continue
        if hold > FIRE_HI:
            break
        if max_adv_h60 < H60_MIN - 1e-15:
            tt += MIN
            continue
        if adv_c >= FIRE_ADV - 1e-15:
            return tt, hold, max_adv_h60
        tt += MIN
    return None


def load_all_trades():
    rows = []
    missing = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            missing.append(lab)
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            t = dict(t)
            t["_lab"] = lab
            rows.append(t)
    return rows, missing


def scale_pnl(t, block_px, noblock_px):
    px_ret = float(t.get("px_ret") or 0)
    block_pnl_actual = float(t.get("pnl") or 0)
    if abs(px_ret) > 1e-12:
        scale = block_pnl_actual / px_ret
    else:
        scale = float(t.get("margin") or 0) or 1.0
    return scale * block_px, scale * noblock_px, scale


def main():
    trades, missing = load_all_trades()
    if missing:
        print(f"MISSING trades months: {missing}", flush=True)
        if len(missing) == len(MONTHS):
            raise SystemExit("no keep_trades — run aave full-window probe first")
    print(f"loaded trades={len(trades)} missing_months={len(missing)}", flush=True)

    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False

    # ---- aixbt full short book ----
    aixbt_rows = []
    seed_kept = False
    n_short = 0
    for t in trades:
        if str(t.get("side") or "") != "short":
            continue
        n_short += 1
        inst = str(t["inst"])
        entry = float(t["entry_px"])
        em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(t["entry_bj"])
        exit_ms = int(t["exit_ts"]) if t.get("exit_ts") else bj_ms(t["exit_bj"])
        by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
        fired = try_aixbt_fire(by, entry, em, exit_ms)
        if not fired:
            continue
        fire_bar, hold, h60 = fired
        # only if fire before actual exit
        if fire_bar + 59_999 >= exit_ms:
            continue
        c = by[fire_bar][3]
        block_px = (entry - c) / entry
        peak0 = peak_before(by, entry, "short", em, fire_bar)
        noblock_px, noblock_reason, noblock_ts = cf_continue(
            by, entry, "short", fire_bar, peak0
        )
        block_pnl, noblock_pnl, scale = scale_pnl(t, block_px, noblock_px)
        delta = block_pnl - noblock_pnl
        tag = "saved" if delta > 1e-9 else ("miskill" if delta < -1e-9 else "tie")
        sym = inst.split("-")[0]
        if sym == "AIXBT" and str(t.get("entry_bj", "")).startswith("2025-01-11"):
            seed_kept = True
        row = {
            "lab": t["_lab"],
            "sym": sym,
            "entry_bj": t.get("entry_bj"),
            "fire_hold_m": hold,
            "h60_adv_pct": round(h60 * 100, 3),
            "aixbt_fire_bj": bj(fire_bar + 59_999),
            "base_exit_bj": t.get("exit_bj"),
            "base_reason": t.get("reason"),
            "base_pnl": round(float(t.get("pnl") or 0), 2),
            "block_pnl": round(block_pnl, 2),
            "noblock_pnl": round(noblock_pnl, 2),
            "noblock_reason": noblock_reason,
            "delta": round(delta, 2),
            "tag": tag,
        }
        aixbt_rows.append(row)
        print(
            f"aixbt {row['lab']} {sym:10} h={hold:3} "
            f"拦={block_pnl:+7.1f} 不拦={noblock_pnl:+7.1f}({noblock_reason}) "
            f"Δ={delta:+7.1f} {tag}",
            flush=True,
        )

    n = len(aixbt_rows)
    n_mis = sum(1 for r in aixbt_rows if r["tag"] == "miskill")
    rate = (n_mis / n) if n else 0.0
    sb = sum(r["block_pnl"] for r in aixbt_rows)
    sn = sum(r["noblock_pnl"] for r in aixbt_rows)
    aixbt_pass = bool(seed_kept and n >= 5 and rate <= 0.20 + 1e-12)
    aixbt_out = {
        "note": "2026-10-23 aixbt h60deep_v2 FULL short-book on aave keep_trades jan25–sep26",
        "n_short": n_short,
        "n": n,
        "n_miskill": n_mis,
        "n_saved": sum(1 for r in aixbt_rows if r["tag"] == "saved"),
        "miskill_rate": round(rate, 4),
        "sum_delta": round(sb - sn, 2),
        "seed_kept": seed_kept,
        "pass": aixbt_pass,
        "missing_months": missing,
        "rows": aixbt_rows,
    }
    OUT_AIXBT.write_text(json.dumps(aixbt_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"--- aixbt fullbook n={n} mis={n_mis} rate={rate:.0%} "
        f"Δ={sb-sn:+.1f} seed={seed_kept} PASS={aixbt_pass}",
        flush=True,
    )

    # ---- h60 loose: actual ct_shape exits on keep_trades ----
    h60_rows = []
    for t in trades:
        if str(t.get("reason") or "") != "ct_shape":
            continue
        inst = str(t["inst"])
        side = str(t.get("side") or "long")
        entry = float(t["entry_px"])
        em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(t["entry_bj"])
        exit_ms = int(t["exit_ts"]) if t.get("exit_ts") else bj_ms(t["exit_bj"])
        fire_bar = (exit_ms // MIN) * MIN
        by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
        peak0 = peak_before(by, entry, side, em, fire_bar)
        noblock_px, noblock_reason, noblock_ts = cf_continue(
            by, entry, side, fire_bar, peak0
        )
        block_pnl = float(t["pnl"])
        px_ret = float(t.get("px_ret") or 0)
        if abs(px_ret) > 1e-12:
            scale = block_pnl / px_ret
        else:
            scale = float(t.get("margin") or 0) or 1.0
        noblock_pnl = scale * noblock_px
        delta = block_pnl - noblock_pnl
        tag = "saved" if delta > 1e-9 else ("miskill" if delta < -1e-9 else "tie")
        row = {
            "lab": t["_lab"],
            "sym": inst.split("-")[0],
            "side": side,
            "entry_bj": t.get("entry_bj"),
            "block_exit_bj": t.get("exit_bj"),
            "noblock_exit_bj": bj(noblock_ts),
            "noblock_reason": noblock_reason,
            "block_pnl": round(block_pnl, 2),
            "noblock_pnl": round(noblock_pnl, 2),
            "delta": round(delta, 2),
            "tag": tag,
        }
        h60_rows.append(row)
        print(
            f"h60 {row['lab']} {row['sym']:10} "
            f"拦={block_pnl:+7.1f} 不拦={noblock_pnl:+7.1f}({noblock_reason}) "
            f"Δ={delta:+7.1f} {tag}",
            flush=True,
        )

    hn = len(h60_rows)
    hmis = sum(1 for r in h60_rows if r["tag"] == "miskill")
    hrate = (hmis / hn) if hn else 0.0
    hsb = sum(r["block_pnl"] for r in h60_rows)
    hsn = sum(r["noblock_pnl"] for r in h60_rows)
    h60_pass = bool(hn >= 5 and hrate <= 0.20 + 1e-12)
    h60_out = {
        "note": (
            "2026-10-23 loose h60 (ct_shape) block vs noblock on aave keep_trades. "
            "拦=实际 ct_shape pnl；不拦=触发后 SL10+trail a3g05。"
        ),
        "n": hn,
        "n_miskill": hmis,
        "n_saved": sum(1 for r in h60_rows if r["tag"] == "saved"),
        "miskill_rate": round(hrate, 4),
        "sum_block": round(hsb, 2),
        "sum_noblock": round(hsn, 2),
        "sum_delta": round(hsb - hsn, 2),
        "pass": h60_pass,
        "missing_months": missing,
        "rows": h60_rows,
    }
    OUT_H60.write_text(json.dumps(h60_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"--- h60 loose n={hn} mis={hmis} rate={hrate:.0%} "
        f"Δ={hsb-hsn:+.1f} PASS={h60_pass}",
        flush=True,
    )
    print(f"-> {OUT_AIXBT.name}", flush=True)
    print(f"-> {OUT_H60.name}", flush=True)


if __name__ == "__main__":
    main()
