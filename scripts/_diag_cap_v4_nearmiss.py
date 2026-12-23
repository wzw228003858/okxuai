# -*- coding: utf-8 -*-
"""cap v4 n=4 未过门：找同形近邻（软峰+峰后绿+瀑布），禁止 thr 网格。"""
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
V4 = FLOW / "F_probe_bj01_cap_exit_screen_v4.json"
OUT = FLOW / "F_diag_cap_v4_nearmiss.json"
TAG = "A_bj01_sm_slv06_fart"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR_MS, MIN_MS = 3_600_000, 60_000
LEVER = float(getattr(ovn, "LEVER", 5.0) or 5.0)

# 近邻窗：比 v4 略松，只为找遗漏形状
PEAK_LO, PEAK_HI = 0.015, 0.03
BOUNCE_MIN = 0.005
HOLD_LO, HOLD_HI = 30, 70
MAE_MIN, RC_MAX = 0.04, -0.04


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _ts_ms(tr: dict, key: str) -> int:
    v = float(tr[key])
    return int(v * 1000) if v < 1e12 else int(v)


def _block_pnl(tr: dict, fire_rc: float) -> float:
    base_pnl = float(tr.get("pnl") or 0)
    base_px = float(tr.get("px_ret") or 0)
    if abs(base_px) > 1e-12:
        return (base_pnl / base_px) * float(fire_rc)
    return float(tr.get("margin") or 0) * LEVER * float(fire_rc)


def _hour_bars(ib, inst, entry_ts, exit_ts):
    out = []
    for href in range(
        (entry_ts // HOUR_MS) * HOUR_MS,
        (exit_ts // HOUR_MS) * HOUR_MS + HOUR_MS,
        HOUR_MS,
    ):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                out.append((int(float(r[0])), *map(float, r[1:5])))
            except Exception:
                continue
    out.sort(key=lambda x: x[0])
    return out


def _scan(bars, entry_px, entry_ts, exit_ts):
    peak = mae = 0.0
    peak_m = None
    max_rc_after = None
    t0m = (entry_ts // MIN_MS) * MIN_MS
    for t, _o, h, l, c in bars:
        if t + 59_999 < entry_ts or t > exit_ts:
            if t > exit_ts:
                break
            continue
        if min(h, l, c, entry_px) <= 0:
            continue
        fav = (h - entry_px) / entry_px
        adv = (entry_px - l) / entry_px
        rc = (c - entry_px) / entry_px
        hold = (t - t0m) // MIN_MS + 1
        if fav > peak + 1e-15:
            peak = fav
            peak_m = hold
            max_rc_after = rc
        elif peak_m is not None and (max_rc_after is None or rc > max_rc_after):
            max_rc_after = rc
        mae = max(mae, adv)
        if peak >= PEAK_HI - 1e-15:
            break
        if peak < PEAK_LO - 1e-15:
            continue
        if max_rc_after is None or max_rc_after < BOUNCE_MIN - 1e-15:
            continue
        if hold < HOLD_LO or hold >= HOLD_HI:
            continue
        if mae >= MAE_MIN - 1e-15 and rc <= RC_MAX + 1e-15:
            return {
                "fire_ts": int(t),
                "fire_bj": _bj(t),
                "hold_m": int(hold),
                "peak_m": int(peak_m),
                "peak_pct": round(peak * 100, 3),
                "bounce_pct": round(float(max_rc_after) * 100, 3),
                "mae_pct": round(mae * 100, 3),
                "rc_pct": round(rc * 100, 3),
                "rc": float(rc),
            }
    return None


def _v4_pass(f: dict) -> bool:
    """严格 v4 条件。"""
    if f["peak_pct"] < 2.0 - 1e-9 or f["peak_pct"] >= 3.0 - 1e-9:
        return False
    if f["bounce_pct"] < 1.0 - 1e-9:
        return False
    if f["hold_m"] < 35 or f["hold_m"] >= 60:
        return False
    if f["mae_pct"] < 5.0 - 1e-9 or f["rc_pct"] > -5.0 + 1e-9:
        return False
    return True


def _why_miss_v4(f: dict) -> list[str]:
    miss = []
    if f["peak_pct"] < 2.0:
        miss.append(f"peak<{2}:{f['peak_pct']}")
    if f["peak_pct"] >= 3.0:
        miss.append(f"peak≥3:{f['peak_pct']}")
    if f["bounce_pct"] < 1.0:
        miss.append(f"bounce<{1}:{f['bounce_pct']}")
    if f["hold_m"] < 35:
        miss.append(f"hold<{35}:{f['hold_m']}")
    if f["hold_m"] >= 60:
        miss.append(f"hold≥60:{f['hold_m']}")
    if f["mae_pct"] < 5.0:
        miss.append(f"mae<{5}:{f['mae_pct']}")
    if f["rc_pct"] > -5.0:
        miss.append(f"rc>{-5}:{f['rc_pct']}")
    return miss


def main() -> None:
    v4 = json.loads(V4.read_text(encoding="utf-8"))
    v4_keys = {
        (h["lab"], h["inst"], str(h.get("entry_bj") or ""))
        for h in v4.get("hits") or []
    }
    print(f"jobs={len(LABS)} workers=1 knife=cap_v4_nearmiss", flush=True)
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    near = []
    for lab in LABS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        trades = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []
        n = 0
        for tr in trades:
            if str(tr.get("side") or "") != "long":
                continue
            inst = str(tr.get("inst") or "")
            entry_px = float(tr.get("entry_px") or 0)
            if not inst or entry_px <= 0:
                continue
            entry_ts, exit_ts = _ts_ms(tr, "entry_ts"), _ts_ms(tr, "exit_ts")
            fire = _scan(_hour_bars(ib, inst, entry_ts, exit_ts), entry_px, entry_ts, exit_ts)
            if not fire or int(fire["fire_ts"]) >= exit_ts - 30_000:
                continue
            key = (lab, inst, str(tr.get("entry_bj") or ""))
            if key in v4_keys or _v4_pass(fire):
                continue
            block = _block_pnl(tr, float(fire["rc"]))
            noblock = float(tr.get("pnl") or 0)
            delta = block - noblock
            tag = "saved" if delta > 1e-6 else ("miskill" if delta < -1e-6 else "tie")
            row = {
                "lab": lab,
                "inst": inst,
                "entry_bj": tr.get("entry_bj"),
                "base_reason": tr.get("reason"),
                "base_pnl": round(noblock, 2),
                "fire_bj": fire["fire_bj"],
                "hold_m": fire["hold_m"],
                "peak_m": fire["peak_m"],
                "peak_pct": fire["peak_pct"],
                "bounce_pct": fire["bounce_pct"],
                "mae_pct": fire["mae_pct"],
                "rc_pct": fire["rc_pct"],
                "block_pnl": round(block, 2),
                "delta": round(delta, 2),
                "tag": tag,
                "miss_v4": _why_miss_v4(fire),
            }
            near.append(row)
            n += 1
        print(f"  {lab} near={n}", flush=True)

    near.sort(key=lambda x: (0 if x["tag"] == "saved" else 1, -abs(x["delta"])))
    # 按缺哪条条件归桶
    by_miss: dict[str, list] = {}
    for r in near:
        k = ",".join(r["miss_v4"]) or "other"
        by_miss.setdefault(k, []).append(
            f"{r['lab']} {r['inst'].split('-')[0]} {r['tag']} Δ{r['delta']:+.1f}"
        )

    out = {
        "note": "v4 外近邻：peak[1.5,3)+bounce≥0.5%+hold[30,70)+mae≥4% rc≤-4%；看缺哪条形状",
        "v4_n_fire": v4.get("n_fire"),
        "n_near": len(near),
        "n_near_saved": sum(1 for r in near if r["tag"] == "saved"),
        "n_near_mis": sum(1 for r in near if r["tag"] == "miskill"),
        "by_miss": {k: {"n": len(v), "sample": v[:12]} for k, v in sorted(by_miss.items(), key=lambda kv: -len(kv[1]))},
        "saved_near": [r for r in near if r["tag"] == "saved"][:30],
        "mis_near": [r for r in near if r["tag"] == "miskill"][:20],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"near={out['n_near']} saved={out['n_near_saved']} mis={out['n_near_mis']}",
        flush=True,
    )
    print("top miss buckets:", flush=True)
    for k, v in list(out["by_miss"].items())[:8]:
        print(f"  [{v['n']}] {k}: {v['sample'][:3]}", flush=True)
    print("saved near (first 8):", flush=True)
    for r in out["saved_near"][:8]:
        print(
            f"  {r['lab']} {r['inst'].split('-')[0]:10} Δ={r['delta']:+.1f} "
            f"peak={r['peak_pct']}% bounce={r['bounce_pct']}% hold={r['hold_m']} "
            f"mae={r['mae_pct']}% miss={r['miss_v4']}",
            flush=True,
        )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
