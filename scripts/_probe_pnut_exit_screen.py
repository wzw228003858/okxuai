# -*- coding: utf-8 -*-
"""pnut_exit 纸面筛误杀（挖新刀）：不拦=现网 aave keep_trades 真实出场。

种子 PNUT 2025-01-13 long SL：早软峰→摸3%后曾收到>−2%→再磨到~12h 才摸5%→仍红 SL。

收紧（松规则误杀31%后按形状加条件，非 thr 网格）：
  long；首 2h peak≥1% 且首触1% hold_m≤15；
  peak 始终 <3%；
  先 mae≥3%，之后收盘曾 >−2%（ease）；
  再 mae≥5% 且该首次摸5% 的 hold_m≥600；收盘仍红 → 市价平。
  不因「曾回到开仓价」作废（有别于 aave）。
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
OUT = FLOW / "F_probe_bj01_pnut_exit_screen_v2_lever.json"
TAG = "A_bj01_sm_slv06_aave"
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR, MIN = 3_600_000, 60_000
SOFT_WIN_M = 120
SOFT_FIRST_MAX_M = 15  # early soft (PNUT @5m); aave needs ≥8
MAE3 = 0.03
EASE_RC = -0.02  # close > -2% after mae3
MAE_FIRE = 0.05
MAE5_MIN_HOLD_M = 600  # seed first mae5 @709
PEAK_LO = 0.01
PEAK_CAP = 0.03
# 与 BT MTM 同口径：pnl ≈ margin×lever×px_ret（缺则用 keep_trades 反推 scale）
LEVER = float(getattr(ovn, "LEVER", 5.0) or 5.0)
SEED = ("jan25", "PNUT-USDT-SWAP", "2025-01-13 00:00:00")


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


def first_pnut_fire(
    by: dict[int, tuple], entry_px: float, em: int, exit_ms: int
) -> tuple[int | None, float, float, float, dict]:
    peak = mae = 0.0
    soft_first_m: int | None = None
    soft_ok = False
    mae3_seen = False
    eased_after_mae3 = False
    mae5_first_m: int | None = None
    last_rc = 0.0
    soft_end = em + SOFT_WIN_M * MIN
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
        if peak >= PEAK_CAP - 1e-15:
            return None, peak, mae, last_rc, {"cancel": "peak>=3%"}
        if soft_first_m is None and peak >= PEAK_LO - 1e-15 and tt <= soft_end:
            soft_first_m = hold_m
            if soft_first_m <= SOFT_FIRST_MAX_M:
                soft_ok = True
            else:
                return None, peak, mae, last_rc, {
                    "cancel": "soft_too_late",
                    "soft_first_m": soft_first_m,
                }
        if not mae3_seen and mae >= MAE3 - 1e-15:
            mae3_seen = True
        if mae3_seen and rc > EASE_RC + 1e-15:
            eased_after_mae3 = True
        if mae5_first_m is None and mae >= MAE_FIRE - 1e-15:
            mae5_first_m = hold_m
        if (
            soft_ok
            and eased_after_mae3
            and mae5_first_m is not None
            and mae5_first_m >= MAE5_MIN_HOLD_M
            and hold_m >= mae5_first_m
            and peak < PEAK_CAP - 1e-15
            and mae >= MAE_FIRE - 1e-15
            and rc < -1e-15
        ):
            return tt, peak, mae, rc, {
                "soft_first_m": soft_first_m,
                "hold_m": hold_m,
                "mae5_first_m": mae5_first_m,
                "eased_after_mae3": True,
            }
        tt += MIN
    return None, peak, mae, last_rc, {
        "soft_ok": soft_ok,
        "soft_first_m": soft_first_m,
        "mae3_seen": mae3_seen,
        "eased_after_mae3": eased_after_mae3,
        "mae5_first_m": mae5_first_m,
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
            fire_t, peak, mae, rc, meta = first_pnut_fire(by, entry_px, em, int(xt))
            if fire_t is None:
                continue
            if fire_t + 59_999 >= int(xt):
                continue  # not earlier than baseline exit
            n_fire += 1
            lab_n += 1
            got = by.get(fire_t)
            c = float(got[3]) if got else entry_px
            px_ret_fire = c / entry_px - 1.0
            margin = float(t.get("margin") or 0)
            base_pnl = float(t.get("pnl") or 0)
            base_px = float(t.get("px_ret") or 0)
            # 拦 PnL 必须带杠杆，与 keep_trades / BT 同账：
            # scale = pnl/px_ret ≈ margin×lever（含费用口径）；禁止只用 margin×rc。
            if abs(base_px) > 1e-12:
                scale = base_pnl / base_px
            elif margin > 0:
                scale = margin * LEVER
            else:
                scale = 0.0
            if margin <= 0 and abs(base_px) > 1e-12:
                margin = abs(base_pnl / (base_px * LEVER)) if abs(LEVER) > 1e-12 else 0.0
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
            if lab == SEED[0] and SEED[1] in inst and entry_bj.startswith("2025-01-13 00:00"):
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
            "pnut_exit v2（ease+mae5≥600）纸面筛：不拦=aave 现网 keep_trades；"
            "拦=规则分钟收盘×(pnl/px_ret≈margin×lever)。挖新刀，未接线。"
            "2026-10-24 修：禁止 margin×rc 无杠杆（曾把 AVAX 假算成救到+20）。"
        ),
        "rule": [
            "long only",
            "first soft peak≥1% in first 2h AND first-touch hold_m≤15",
            "peak always <3% (cancel if ≥3%)",
            "after mae≥3%, close once >−2% (ease)",
            "first mae≥5% hold_m≥600; close still red → market flat",
            "do NOT cancel on reclaim-to-entry (unlike aave)",
        ],
        "rule_ver": "v2_ease_mae5ge600",
        "pnl_scale": "block= (base_pnl/base_px_ret)*fire_rc ; fallback margin*LEVER*rc",
        "lever_fallback": LEVER,
        "seed": {
            "inst": SEED[1],
            "entry_bj": SEED[2],
            "hit": seed_hit,
        },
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
        if "PNUT" in h["inst"] and h["lab"] == "jan25":
            print(
                f"  SEED {h['tag']} fire@{h['fire_bj']} "
                f"base={h['base_reason']} {h['noblock_pnl']:+.1f} "
                f"block={h['block_pnl']:+.1f} Δ={h['delta']:+.1f}",
                flush=True,
            )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
