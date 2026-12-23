# -*- coding: utf-8 -*-
"""特殊出场拦/不拦：不拦 = 完整基线（leave-one-out 父栈真实出场）。

拦 = aave 现网栈该笔特殊出场实际 pnl。
不拦 =
  - aave_exit → 同入场在 wifseed 的真实出场
  - wif_exit  → 同入场在 act10p70 的真实出场
  - vh/park4/fade3/act10 → 同入场在 ake（无这些过程出场）的真实出场
  - ct_shape(h60) → 无「无 h60」全窗父栈；从开火后走现网其余路径近似
    （shallow_mae + SL10% + trail a3g05），禁止只拿 SL+trail 当不拦。

PnL 对齐：不拦 = parent.px_ret * (block_pnl / block.px_ret)，消除复利保证金差。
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
OUT = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
OUT_H60 = FLOW / "F_probe_bj01_h60_loose_aave_block_vs_base.json"
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR, MIN = 3_600_000, 60_000
SPECIAL = [
    ("ct_shape", "h60"),
    ("vh_exit", "vh"),
    ("park4_exit", "park4"),
    ("fade3_exit", "fade3"),
    ("act10_exit", "act10"),
    ("wif_exit", "wif"),
    ("aave_exit", "aave"),
]
PARENT_TAG = {
    "aave_exit": "A_bj01_sm_slv06_wifseed",
    "wif_exit": "A_bj01_sm_slv06_act10p70",
    "act10_exit": "A_bj01_sm_slv06_ake",
    "fade3_exit": "A_bj01_sm_slv06_ake",
    "park4_exit": "A_bj01_sm_slv06_ake",
    "vh_exit": "A_bj01_sm_slv06_ake",
    # ct_shape: no parent without h60 — path CF below
}
SL = 0.10
TRAIL_ARM = 0.03
TRAIL_GAP = 0.005
SM_PEAK = 0.01
SM_MAE = 0.08
MAX_AHEAD_H = 72


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def load_tag(tag: str) -> dict:
    out = {}
    for lab in MONTHS:
        p = FLOW / f"F_trades_{tag}_{lab}.json"
        if not p.exists():
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            key = (lab, t.get("inst"), str(t.get("entry_bj")), str(t.get("side")))
            out[key] = t
    return out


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


def peak_before_fire(by, entry, side, em, fire_bar) -> float:
    is_long = side == "long"
    peak = 0.0
    tt = (em // MIN) * MIN
    while tt <= fire_bar:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            h, l = got[1], got[2]
            if is_long:
                peak = max(peak, (h - entry) / entry)
            else:
                peak = max(peak, (entry - l) / entry)
        tt += MIN
    return peak


def cf_h60_rest_stack(by, entry, side, em, from_ts, peak0) -> tuple[float, str, int]:
    """h60 不拦：开火后走 shallow_mae + SL + trail（现网非 h60 子集近似）。"""
    is_long = side == "long"
    peak = float(peak0)
    mae = 0.0
    t0 = (int(from_ts) // MIN) * MIN + MIN
    end = t0 + MAX_AHEAD_H * HOUR
    tt = t0
    last_c, last_ts = entry, int(from_ts)
    # rebuild peak/mae from entry through fire for sm state
    tscan = (em // MIN) * MIN
    while tscan <= from_ts:
        got = by.get(tscan)
        if got and got[0] > 0 and tscan + 59_999 >= em:
            o, h, l, c = got
            if is_long:
                peak = max(peak, (h - entry) / entry)
                mae = max(mae, (entry - l) / entry)
            else:
                peak = max(peak, (entry - l) / entry)
                mae = max(mae, (h - entry) / entry)
        tscan += MIN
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
            mae = max(mae, adv)
            # shallow_mae long_only
            if peak < SM_PEAK - 1e-15 and mae >= SM_MAE - 1e-15 and rc < 0:
                return rc, "shallow_mae", tt + 59_999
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
            mae = max(mae, adv)
            if adv >= SL - 1e-15:
                ret = (entry - o) / entry if (o - entry) / entry >= SL - 1e-15 else -SL
                return ret, "sl", tt + 59_999
            if peak >= TRAIL_ARM - 1e-15 and rc <= peak - TRAIL_GAP + 1e-15:
                return rc, "trail", tt + 59_999
        tt += MIN
    if is_long:
        ret = (last_c - entry) / entry
    else:
        ret = (entry - last_c) / entry
    return ret, "timeout", last_ts + 59_999


def main() -> None:
    parents = {tag: load_tag(tag) for tag in set(PARENT_TAG.values())}
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    by_reason: dict[str, list] = {k: [] for k, _ in SPECIAL}
    label = {k: lab for k, lab in SPECIAL}
    n_miss = 0

    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            continue
        trades = json.loads(p.read_text(encoding="utf-8"))
        for t in trades:
            reason = str(t.get("reason") or "")
            if reason not in by_reason:
                continue
            inst = str(t["inst"])
            side = str(t.get("side") or "long")
            entry = float(t["entry_px"])
            block_pnl = float(t["pnl"])
            px_ret = float(t.get("px_ret") or 0)
            em = int(t["entry_ts"])
            exit_ts = int(t["exit_ts"])
            fire_bar = (exit_ts // MIN) * MIN
            key = (lab, inst, str(t.get("entry_bj")), side)
            scale = (block_pnl / px_ret) if abs(px_ret) > 1e-12 else float(t.get("margin") or 0)

            if reason == "ct_shape":
                by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
                peak0 = peak_before_fire(by, entry, side, em, fire_bar)
                cf_ret, cf_reason, cf_ts = cf_h60_rest_stack(
                    by, entry, side, em, fire_bar, peak0
                )
                noblock_pnl = scale * cf_ret
                noblock_exit_bj = bj(cf_ts)
                parent_tag = "path:sm+sl+trail"
            else:
                ptag = PARENT_TAG[reason]
                pt = parents[ptag].get(key)
                if not pt:
                    n_miss += 1
                    print(f"MISS {label[reason]} {lab} {inst} {t.get('entry_bj')}", flush=True)
                    continue
                p_px = float(pt.get("px_ret") or 0)
                noblock_pnl = scale * p_px
                cf_reason = str(pt.get("reason") or "")
                noblock_exit_bj = str(pt.get("exit_bj") or "")
                parent_tag = ptag

            if block_pnl > noblock_pnl + 1e-9:
                tag = "saved"
            elif noblock_pnl > block_pnl + 1e-9:
                tag = "miskill"
            else:
                tag = "tie"
            row = {
                "lab": lab,
                "sym": inst.split("-")[0],
                "side": side,
                "entry_bj": t.get("entry_bj"),
                "block_exit_bj": t.get("exit_bj"),
                "noblock_exit_bj": noblock_exit_bj,
                "noblock_reason": cf_reason,
                "noblock_source": parent_tag,
                "block_pnl": round(block_pnl, 2),
                "noblock_pnl": round(noblock_pnl, 2),
                "delta": round(block_pnl - noblock_pnl, 2),
                "tag": tag,
            }
            by_reason[reason].append(row)
            print(
                f"{label[reason]:6} {lab} {row['sym']:8} "
                f"拦={block_pnl:+7.1f} 不拦={noblock_pnl:+7.1f}({cf_reason}) "
                f"Δ={row['delta']:+7.1f} {row['tag']}",
                flush=True,
            )

    summary = {}
    for reason, lab in SPECIAL:
        rows = by_reason[reason]
        sb = sum(r["block_pnl"] for r in rows)
        sn = sum(r["noblock_pnl"] for r in rows)
        summary[lab] = {
            "reason": reason,
            "n": len(rows),
            "n_miskill": sum(1 for r in rows if r["tag"] == "miskill"),
            "n_saved": sum(1 for r in rows if r["tag"] == "saved"),
            "n_tie": sum(1 for r in rows if r["tag"] == "tie"),
            "sum_block": round(sb, 2),
            "sum_noblock": round(sn, 2),
            "sum_delta": round(sb - sn, 2),
            "rows": rows,
        }

    only = (os.environ.get("BT_BLOCK_ONLY") or "").strip().lower()
    if only:
        summary = {k: v for k, v in summary.items() if k == only}
    payload = {
        "note": (
            "2026-10-23 各特殊出场拦/不拦对照（aave 现网栈）。"
            "拦=实际特殊出场 pnl；不拦=完整基线 leave-one-out 父栈真实出场"
            "（aave→wifseed，wif→act10p70，vh/park4/fade3/act10→ake；"
            "h60 无无ct_shape父栈→开火后 sm+SL+trail 路径近似）。"
            "误杀=Δ=拦−不拦<0。PnL 按 block 保证金对齐 parent.px_ret。"
        ),
        "tag": TAG,
        "stack": "aave+vh+park4+fade3+act10+wif+loose_h60",
        "noblock_mode": "full_baseline_leave_one_out",
        "n_parent_miss": n_miss,
        "by_exit": summary,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if "h60" in summary:
        h60_payload = {
            **payload,
            "note": payload["note"] + " 本文件侧重 h60。",
            "by_exit": {"h60": summary["h60"]},
        }
        OUT_H60.write_text(
            json.dumps(h60_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print("---", flush=True)
    for lab, s in summary.items():
        print(
            f"{lab:6} n={s['n']:3} 拦={s['sum_block']:+8.1f} "
            f"不拦={s['sum_noblock']:+8.1f} Δ={s['sum_delta']:+8.1f} "
            f"mis={s['n_miskill']} saved={s['n_saved']} tie={s.get('n_tie', 0)}",
            flush=True,
        )
    print(f"miss={n_miss} -> {OUT.name}", flush=True)


if __name__ == "__main__":
    main()
