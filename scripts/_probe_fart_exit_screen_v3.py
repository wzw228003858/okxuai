# -*- coding: utf-8 -*-
"""fart_exit v3 纸面筛：种子两段形 —— 早砸后曾收回绿，再破 −5%。

相对 v2 遗漏条件（对照路径）：
  种子 mae2@6m → 曾收盘≥入场（maxRc +0.85%）→ 峰仍<1% → ~61m mae≥5%且rc≤−5%。
  大 trail 误杀多为直砸（mae2 后从未翻绿）或 mae3 后漫长磨再破。

v3 规则：
  long；peak 始终 <1%（≥1% 作废）；
  首 60m mae≥2%；
  mae≥2% 之后、开火前：曾有收盘 ≥ 入场（翻绿）；
  mae≥3% 之后、开火前：收盘从未回到 > −1.5%（无 mae3 后 ease）；
  hold≥60m；mae≥5% 且收盘 rc≤−5% → 开火。
不拦=pnut keep_trades；拦 PnL 带杠杆。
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
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_fart_exit_screen_v3.json"
TAG = "A_bj01_sm_slv06_pnut"
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR, MIN = 3_600_000, 60_000
HOLD_MIN_M = 60
PEAK_CAP = 0.01
MAE_FIRE = 0.05
RC_FIRE = -0.05
MAE_H1 = 0.02
MAE3_EASE_CAP = -0.015  # after mae3, close > this = ease (cancel fire path)
LEVER = float(getattr(ovn, "LEVER", 5.0) or 5.0)
SEED = ("feb25", "FARTCOIN-USDT-SWAP", "2025-02-23 00:00:00")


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


def first_fart_fire(
    by: dict[int, tuple], entry_px: float, em: int, exit_ms: int
) -> tuple[int | None, float, float, float, dict]:
    peak = mae = 0.0
    mae_h1 = 0.0
    saw_mae2 = False
    saw_mae3 = False
    green_after_mae2 = False
    ease_after_mae3 = False
    last_rc = 0.0
    tt = em
    end = int(exit_ms)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        _o, h, l, c = got
        if h <= 0 or l <= 0 or c <= 0:
            tt += MIN
            continue
        fav = h / entry_px - 1.0
        adv = (entry_px - l) / entry_px
        rc = c / entry_px - 1.0
        last_rc = rc
        hold_m = (tt - em) // MIN + 1
        if fav > peak + 1e-15:
            peak = fav
        mae = max(mae, adv)
        if hold_m <= 60:
            mae_h1 = max(mae_h1, adv)
        if mae >= 0.02 - 1e-15:
            saw_mae2 = True
        if mae >= 0.03 - 1e-15:
            saw_mae3 = True
        if saw_mae2 and rc >= -1e-15:
            green_after_mae2 = True
        if saw_mae3 and rc > MAE3_EASE_CAP + 1e-15:
            ease_after_mae3 = True
        if peak >= PEAK_CAP - 1e-15:
            return None, peak, mae, last_rc, {"cancel": "peak>=1%"}
        if ease_after_mae3:
            # once eased after mae3, this leg no longer matches seed two-phase dump
            tt += MIN
            continue
        if (
            hold_m >= HOLD_MIN_M
            and peak < PEAK_CAP - 1e-15
            and mae_h1 >= MAE_H1 - 1e-15
            and green_after_mae2
            and saw_mae3
            and mae >= MAE_FIRE - 1e-15
            and rc <= RC_FIRE + 1e-15
        ):
            return (
                tt,
                peak,
                mae,
                rc,
                {
                    "hold_m": hold_m,
                    "mae_h1": round(mae_h1 * 100, 3),
                    "green_after_mae2": True,
                },
            )
        tt += MIN
    return None, peak, mae, last_rc, {
        "mae_h1": round(mae_h1 * 100, 3),
        "green_after_mae2": green_after_mae2,
        "ease_after_mae3": ease_after_mae3,
    }


def main() -> None:
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=keep_ms,
        keep_to_ms=last_ms + HOUR,
        http_workers=4,
    )
    ib.drop_cache_daily = False

    hits: list[dict] = []
    n_long = n_fire = n_mis = n_saved = n_tie = 0
    seed_hit = False

    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            print(f"{lab}: MISSING", flush=True)
            continue
        rows = json.loads(p.read_text(encoding="utf-8"))
        lab_n = lab_mis = lab_saved = 0
        for t in rows:
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            et = float(t["entry_ts"])
            xt = float(t["exit_ts"])
            if et < 1e12:
                et *= 1000.0
                xt *= 1000.0
            em = int(et) // MIN * MIN
            entry_px = float(t["entry_px"])
            by = load_bars(ib, str(t["inst"]), em, int(xt))
            fire_t, peak, mae, rc, meta = first_fart_fire(by, entry_px, em, int(xt))
            if fire_t is None:
                continue
            if fire_t + 59_999 >= int(xt):
                continue
            n_fire += 1
            lab_n += 1
            got = by.get(fire_t)
            c = float(got[3]) if got else entry_px
            px_ret_fire = c / entry_px - 1.0
            base_pnl = float(t.get("pnl") or 0)
            base_px = float(t.get("px_ret") or 0)
            margin = float(t.get("margin") or 0)
            if abs(base_px) > 1e-12:
                scale = base_pnl / base_px
            elif margin > 0:
                scale = margin * LEVER
            else:
                scale = 0.0
            block_pnl = scale * px_ret_fire
            noblock_pnl = base_pnl
            delta = block_pnl - noblock_pnl
            if delta > 1e-9:
                tag = "saved"
                n_saved += 1
                lab_saved += 1
            elif delta < -1e-9:
                tag = "miskill"
                n_mis += 1
                lab_mis += 1
            else:
                tag = "tie"
                n_tie += 1
            inst = str(t.get("inst") or "")
            entry_bj = str(t.get("entry_bj") or "")
            if lab == SEED[0] and SEED[1] in inst and entry_bj.startswith("2025-02-23"):
                seed_hit = True
            hits.append(
                {
                    "lab": lab,
                    "inst": inst,
                    "entry_bj": entry_bj,
                    "base_exit_bj": t.get("exit_bj"),
                    "base_reason": t.get("reason"),
                    "fire_bj": bj(fire_t + 59_999),
                    "hold_m_fire": (fire_t - em) // MIN + 1,
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                    "rc_pct": round(rc * 100, 3),
                    "block_pnl": round(block_pnl, 2),
                    "noblock_pnl": round(noblock_pnl, 2),
                    "delta": round(delta, 2),
                    "tag": tag,
                    "meta": meta,
                }
            )
        print(
            f"{lab}: fire={lab_n} saved={lab_saved} miskill={lab_mis}",
            flush=True,
        )

    rate = (n_mis / n_fire) if n_fire else 0.0
    gate = n_fire >= 5 and rate <= 0.20 + 1e-15 and seed_hit
    payload = {
        "note": (
            "fart_exit v3 纸面筛：不拦=pnut keep_trades；"
            "拦=(pnl/px_ret)*fire_rc 带杠杆。挖新刀，未接线。"
        ),
        "rule": [
            "long only",
            "peak always <1% (cancel if ≥1%)",
            "first 60m mae ≥2%",
            "after mae≥2%: close once ≥ entry (green reclaim)",
            "after mae≥3%: never ease close > −1.5% before fire",
            "hold≥60m",
            "mae≥5% and close rc≤−5% → market flat",
        ],
        "rule_ver": "v3_green_after_mae2_no_ease_mae3",
        "pnl_scale": "block=(base_pnl/base_px_ret)*fire_rc ; fallback margin*LEVER*rc",
        "lever_fallback": LEVER,
        "seed": {"inst": SEED[1], "entry_bj": SEED[2], "hit": seed_hit},
        "n_long": n_long,
        "n_fire": n_fire,
        "n_saved": n_saved,
        "n_miskill": n_mis,
        "n_tie": n_tie,
        "miskill_rate": round(rate, 4),
        "gate_pass": gate,
        "gate": "n_fire≥5 and miskill_rate≤0.20 and seed_hit",
        "sum_delta": round(sum(h["delta"] for h in hits), 2),
        "hits": hits,
        "miskills": [h for h in hits if h["tag"] == "miskill"],
        "saved": [h for h in hits if h["tag"] == "saved"],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"TOTAL fire={n_fire} saved={n_saved} miskill={n_mis} "
        f"rate={rate:.1%} seed={seed_hit} GATE={'PASS' if gate else 'FAIL'} "
        f"sumΔ={payload['sum_delta']:+.1f}",
        flush=True,
    )
    for h in payload["miskills"]:
        print(
            f"  MIS {h['lab']} {h['inst']} fire@{h['fire_bj']} "
            f"base={h['base_reason']} {h['noblock_pnl']:+.1f} "
            f"block={h['block_pnl']:+.1f} Δ={h['delta']:+.1f}",
            flush=True,
        )
    for h in hits:
        if "FARTCOIN" in h["inst"] and h["lab"] == "feb25" and h["entry_bj"].startswith(
            "2025-02-23"
        ):
            print(
                f"  SEED {h['tag']} fire@{h['fire_bj']} "
                f"base={h['base_reason']} {h['noblock_pnl']:+.1f} "
                f"block={h['block_pnl']:+.1f} Δ={h['delta']:+.1f}",
                flush=True,
            )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
