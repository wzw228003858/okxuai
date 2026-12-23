# -*- coding: utf-8 -*-
"""Re-screen h60 after mae>=5.5% + bounce<=5% on aave keep_trades.

1) Re-filter existing ct_shape fires (block_vs_base + shape feats).
2) Walk other long legs: would new rule fire before actual exit? If yes, tag
   拦 vs 不拦(=actual) — 误杀 if fire_pnl < actual.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
SHAPE = FLOW / "F_diag_h60_shape_split_saved_vs_miskill.json"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
OUT = FLOW / "F_probe_bj01_h60_mae055_bounce05_rescreen.json"
HOUR, MIN = 3_600_000, 60_000
MIN_MAE = 0.055
MAX_BOUNCE = 0.05
N_BARS = 30
MAX_HOLD = 60
PEAK_CAP = 0.01
STUCK_RC = 0.01
CLOSE_RC = 0.03
WIN_DOWN = 15
WIN_NET = 0.01
NET_LAST = 0.02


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


def would_fire_new(by, entry: float, em: int, until_ts: int) -> dict | None:
    """First minute where tightened h60 fires; None if never before until_ts."""
    bars = []
    tt = (em // MIN) * MIN
    end = min(until_ts, em + MAX_HOLD * MIN)
    while tt <= end:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            bars.append((tt, *got))
            if len(bars) < N_BARS:
                tt += MIN
                continue
            hold_m = (tt + 59_999 - em) / 60_000.0
            if hold_m < N_BARS or hold_m >= MAX_HOLD:
                tt += MIN
                continue
            peak = mae = 0.0
            noreclaim = stuck = 0
            for _, _o, h, l, c in bars:
                peak = max(peak, h / entry - 1.0)
                mae = max(mae, (entry - l) / entry)
                rc_i = c / entry - 1.0
                noreclaim = 0 if c >= entry - 1e-15 else noreclaim + 1
                if peak < PEAK_CAP - 1e-15 and rc_i <= -STUCK_RC + 1e-15:
                    stuck += 1
                else:
                    stuck = 0
            if (
                peak >= PEAK_CAP - 1e-15
                or noreclaim < N_BARS
                or stuck < N_BARS
                or mae < MIN_MAE - 1e-15
            ):
                tt += MIN
                continue
            win = bars[-N_BARS:]
            closes = [b[4] for b in win]
            lows = [b[3] for b in win]
            highs = [b[2] for b in win]
            rc = closes[-1] / entry - 1.0
            if rc > -CLOSE_RC + 1e-15:
                tt += MIN
                continue
            downs = sum(1 for i in range(1, N_BARS) if closes[i] < closes[i - 1] - 1e-15)
            net = (closes[0] - closes[-1]) / closes[0]
            half = max(1, N_BARS // 2)
            net_last = (closes[-half] - closes[-1]) / closes[-half]
            if downs < WIN_DOWN or net < WIN_NET - 1e-15:
                tt += MIN
                continue
            if net_last < NET_LAST - 1e-15:
                tt += MIN
                continue
            if any(h >= entry - 1e-15 for h in highs):
                tt += MIN
                continue
            bounce = (max(closes) - min(lows)) / entry
            if bounce > MAX_BOUNCE + 1e-15:
                tt += MIN
                continue
            return {
                "fire_ts": tt + 59_999,
                "hold_m": round(hold_m, 2),
                "mae": round(mae, 5),
                "rc": round(rc, 5),
                "bounce": round(bounce, 5),
                "downs": downs,
                "net_last": round(net_last, 5),
            }
        tt += MIN
    return None


def main() -> None:
    shape = json.loads(SHAPE.read_text(encoding="utf-8"))
    block = json.loads(BLOCK.read_text(encoding="utf-8"))["by_exit"]["h60"]
    # --- part1: re-filter known fires ---
    kept = []
    dropped = []
    for r in shape["rows"]:
        ok = (
            float(r.get("mae") or 0) >= MIN_MAE - 1e-15
            and float(r.get("bounce") or 0) <= MAX_BOUNCE + 1e-15
        )
        row = {
            "lab": r["lab"],
            "sym": r["sym"],
            "old_tag": r["tag"],
            "delta": r["delta"],
            "block_pnl": r["block_pnl"],
            "noblock_pnl": r["noblock_pnl"],
            "mae": r.get("mae"),
            "bounce": r.get("bounce"),
            "keep": ok,
        }
        (kept if ok else dropped).append(row)
        print(
            f"{'KEEP' if ok else 'DROP'} {r['tag']:7} {r['lab']} {r['sym']:8} "
            f"mae={r.get('mae')} bounce={r.get('bounce')} Δ={r['delta']:+.1f}",
            flush=True,
        )
    sum_d_kept = sum(float(x["delta"]) for x in kept)
    n_mis_kept = sum(1 for x in kept if x["old_tag"] == "miskill")
    print(
        f"\nPART1 known fires: keep={len(kept)} drop={len(dropped)} "
        f"miskill_in_keep={n_mis_kept} sumΔ_keep={sum_d_kept:+.1f}",
        flush=True,
    )

    # --- part2: scan other longs for new fires ---
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    known = {(r["lab"], r["sym"]) for r in shape["rows"]}
    new_fires = []
    months = [
        "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
        "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
        "jul26", "aug26", "sep26",
    ]
    for lab in months:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            reason = str(t.get("reason") or "")
            if reason == "ct_shape":
                continue  # already in part1
            sym = str(t["inst"]).split("-")[0]
            if (lab, sym) in known:
                continue
            em = int(t["entry_ts"])
            exit_ts = int(t["exit_ts"])
            # only scan if held >= 30m and had chance under 60m
            if exit_ts - em < N_BARS * MIN:
                continue
            entry = float(t["entry_px"])
            actual_pnl = float(t["pnl"])
            by = load_bars(ib, str(t["inst"]), em, min(exit_ts, em + MAX_HOLD * MIN) + HOUR)
            hit = would_fire_new(by, entry, em, exit_ts)
            if not hit:
                continue
            # 拦 ≈ scale actual path ret at fire close
            fire_bar = (hit["fire_ts"] // MIN) * MIN
            got = by.get(fire_bar)
            if not got or got[0] <= 0:
                continue
            fire_c = got[3]
            fire_ret = fire_c / entry - 1.0
            px_ret = float(t.get("px_ret") or 0)
            scale = (actual_pnl / px_ret) if abs(px_ret) > 1e-12 else float(t["margin"])
            block_pnl = scale * fire_ret
            noblock_pnl = actual_pnl  # actual continued path
            delta = block_pnl - noblock_pnl
            tag = "miskill" if delta < -1e-9 else ("saved" if delta > 1e-9 else "tie")
            row = {
                "lab": lab,
                "sym": sym,
                "actual_reason": reason,
                "tag": tag,
                "block_pnl": round(block_pnl, 2),
                "noblock_pnl": round(noblock_pnl, 2),
                "delta": round(delta, 2),
                **hit,
            }
            new_fires.append(row)
            print(
                f"NEW  {tag:7} {lab} {sym:8} actual={reason} "
                f"拦={block_pnl:+.1f} 不拦={noblock_pnl:+.1f} Δ={delta:+.1f} "
                f"mae={hit['mae']} bounce={hit['bounce']}",
                flush=True,
            )

    n_new_mis = sum(1 for r in new_fires if r["tag"] == "miskill")
    sum_new_d = sum(float(r["delta"]) for r in new_fires)
    payload = {
        "note": (
            "2026-10-22 h60 收紧 rescreen：min_mae=0.055 + max_bounce=0.05。"
            "PART1=旧 ct_shape 命中再滤；PART2=其它多单路径是否新触发。"
            "误杀=拦不如不拦。"
        ),
        "rule": {"min_mae": MIN_MAE, "max_bounce": MAX_BOUNCE},
        "part1": {
            "n_keep": len(kept),
            "n_drop": len(dropped),
            "n_miskill_in_keep": n_mis_kept,
            "sum_delta_keep": round(sum_d_kept, 2),
            "kept": kept,
            "dropped": dropped,
        },
        "part2": {
            "n_new_fire": len(new_fires),
            "n_miskill": n_new_mis,
            "sum_delta": round(sum_new_d, 2),
            "rows": new_fires,
        },
        "pass": n_mis_kept == 0 and n_new_mis == 0 and sum_d_kept >= 0,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\nPART2 new fires={len(new_fires)} miskill={n_new_mis} sumΔ={sum_new_d:+.1f}",
        flush=True,
    )
    print(f"PASS={payload['pass']} -> {OUT.name}", flush=True)


if __name__ == "__main__":
    main()
