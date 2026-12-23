# -*- coding: utf-8 -*-
"""Path features at process-wif fire vs later outcome (act10 baseline)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
_CACHE: dict[str, dict[int, tuple[float, float, float, float]]] = {}


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def entry_ms(t) -> int:
    et = float(t.get("entry_ts") or 0)
    if et < 1e12:
        et *= 1000
    return int(et) // 60_000 * 60_000


def exit_ms(t) -> int:
    et = float(t.get("exit_ts") or 0)
    if et < 1e12:
        et *= 1000
    return int(et)


def load_1m_map(inst: str) -> dict[int, tuple[float, float, float, float]]:
    if inst in _CACHE:
        return _CACHE[inst]
    by: dict[int, tuple[float, float, float, float]] = {}
    for r in load_stored_candles(inst, "1m") or []:
        try:
            ts = int(float(r[0]))
            by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except Exception:
            continue
    _CACHE[inst] = by
    print(f"  loaded {inst} 1m n={len(by)}", flush=True)
    return by


def features(inst: str, entry_px: float, em: int, fire_ms: int):
    by = load_1m_map(inst)
    peak = mae = mae60 = 0.0
    reclaim = False
    n_red = n_bars = 0
    last_rc = 0.0
    end60 = em + 60 * 60_000
    tt = em
    hit_bars = 0
    while tt <= fire_ms:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            hit_bars += 1
            h, l, c = got[1], got[2], got[3]
            fav = h / entry_px - 1.0
            adv = (entry_px - l) / entry_px
            rc = c / entry_px - 1.0
            peak = max(peak, fav)
            mae = max(mae, adv)
            if tt < end60:
                mae60 = max(mae60, adv)
            if c >= entry_px - 1e-15:
                reclaim = True
            n_bars += 1
            if rc < 0:
                n_red += 1
            last_rc = rc
        tt += 60_000
    hold_m = max(1, (fire_ms - em) // 60_000 + 1)
    after_peak = peak
    after_reclaim = False
    after_arm = False
    tt = fire_ms + 60_000
    end = fire_ms + 6 * 3600_000
    while tt <= end:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h, c = got[1], got[3]
            fav = h / entry_px - 1.0
            after_peak = max(after_peak, fav)
            if c >= entry_px - 1e-15:
                after_reclaim = True
            if fav >= 0.03 - 1e-15:
                after_arm = True
        tt += 60_000
    return {
        "hold_m": hold_m,
        "hit_bars": hit_bars,
        "peak_pct": round(peak * 100, 3),
        "mae_pct": round(mae * 100, 3),
        "mae60_pct": round(mae60 * 100, 3),
        "rc_pct": round(last_rc * 100, 3),
        "red_frac": round(n_red / max(1, n_bars), 3),
        "reclaim": reclaim,
        "after_reclaim_6h": after_reclaim,
        "after_arm3_6h": after_arm,
        "after_peak_pct": round(after_peak * 100, 3),
    }


def main() -> None:
    wif = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_wif_jan25.json").read_text(encoding="utf-8")
    )
    base = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_act10p70_jan25.json").read_text(
            encoding="utf-8"
        )
    )
    bix = {}
    for t in base:
        inst = str(t.get("inst") or "")
        bix.setdefault((inst, entry_ms(t)), t)

    rows = [t for t in wif if str(t.get("reason") or "") == "wif_exit"]
    print(
        f"{'inst':18} {'tag':8} {'hold':>4} {'hit':>4} {'peak':>6} {'mae':>6} "
        f"{'m60':>6} {'rc':>7} {'redF':>5} | after_rc after_arm after_pk  base"
    )
    for t in sorted(rows, key=entry_ms):
        inst = str(t["inst"])
        em = entry_ms(t)
        fire = (exit_ms(t) // 60_000) * 60_000
        entry_px = float(t["entry_px"])
        f = features(inst, entry_px, em, fire)
        b = bix.get((inst, em))
        if b and float(b.get("pnl") or 0) > 0:
            tag = "MISKILL"
        elif b and float(t.get("pnl") or 0) + 1 < float(b.get("pnl") or 0):
            tag = "worse"
        elif b:
            tag = "saved"
        else:
            tag = "nomatch"
        br = f"{b.get('reason')} {float(b.get('pnl') or 0):+.1f}" if b else "-"
        print(
            f"{inst:18} {tag:8} {f['hold_m']:4d} {f['hit_bars']:4d} "
            f"{f['peak_pct']:6.2f} {f['mae_pct']:6.2f} {f['mae60_pct']:6.2f} "
            f"{f['rc_pct']:7.2f} {f['red_frac']:5.2f} | "
            f"{str(f['after_reclaim_6h']):5} {str(f['after_arm3_6h']):5} "
            f"{f['after_peak_pct']:7.2f}  {br}"
        )


if __name__ == "__main__":
    main()
