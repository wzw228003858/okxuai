"""Walk-forward: structure prediction vs later realized candles; tune calib."""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles
from okxuai.paths import app_root
from okxuai.structure_pred_calib import PredCalib, apply_forward_bounds, save_calib


@dataclass
class HorStat:
    n: int = 0
    contain: int = 0  # full candle inside pred±eps
    close_in: int = 0
    mid_abs: float = 0.0
    width_sum: float = 0.0
    # signed: realized mid - pred mid ( >0 means price ran above prediction)
    mid_bias: float = 0.0
    # how much extra pad (pts) needed so candle fits
    extra_pad: float = 0.0
    pierce_hi: int = 0
    pierce_lo: int = 0


def _score_one(
    st: StructureState,
    rows: list[list[str]],
    i: int,
    h: int,
    *,
    calib: Optional[PredCalib],
    eps: float = 0.5,
) -> Optional[dict[str, float]]:
    j = i + h
    if j >= len(rows) or not st.kind.is_tradable:
        return None
    if st.kind.is_channel and st.anchor_i >= 0:
        if calib is not None:
            lo, hi = apply_forward_bounds(st, j, from_i=i, calib=calib)
        else:
            lo, hi = st.bounds_at(j)
    else:
        lo, hi = st.pred_low, st.pred_high
        if calib is not None and calib.pad_scale != 1.0:
            mid = (lo + hi) / 2.0
            half = (hi - lo) / 2.0 * float(calib.pad_scale)
            lo, hi = mid - half, mid + half
    if hi <= lo:
        return None
    rh, rl, rc = float(rows[j][2]), float(rows[j][3]), float(rows[j][4])
    mid_p = (lo + hi) / 2.0
    mid_r = (rh + rl) / 2.0
    w = hi - lo
    # extra pad needed
    need_up = max(0.0, rh - hi)
    need_dn = max(0.0, lo - rl)
    extra = max(need_up, need_dn)
    return {
        "contain": 1.0 if (rl >= lo - eps and rh <= hi + eps) else 0.0,
        "close_in": 1.0 if (lo - eps <= rc <= hi + eps) else 0.0,
        "mid_abs": abs(mid_r - mid_p),
        "mid_bias": mid_r - mid_p,
        "width": w,
        "extra_pad": extra,
        "pierce_hi": 1.0 if rh > hi + eps else 0.0,
        "pierce_lo": 1.0 if rl < lo - eps else 0.0,
        "kind": 1.0 if st.kind.is_channel else 0.0,
    }


def walk_eval(
    rows: list[list[str]],
    *,
    horizons: tuple[int, ...] = (1, 2, 3, 4, 6),
    step: int = 8,
    start: int = 80,
    calib: Optional[PredCalib] = None,
    end: Optional[int] = None,
) -> dict[str, Any]:
    from okxuai.structure_detect import discover

    end_i = end if end is not None else len(rows) - max(horizons) - 1
    by_h: dict[int, HorStat] = {h: HorStat() for h in horizons}
    by_kind_h: dict[str, dict[int, HorStat]] = defaultdict(lambda: {h: HorStat() for h in horizons})

    for i in range(start, end_i, step):
        # cold discover at i — matches "prediction from history so far"
        snap = discover(rows[: i + 1], allow_soft=True, use_15m_assist=False)
        if not snap.kind.is_tradable:
            continue
        for h in horizons:
            s = _score_one(snap, rows, i, h, calib=calib)
            if s is None:
                continue
            hs = by_h[h]
            hs.n += 1
            hs.contain += int(s["contain"])
            hs.close_in += int(s["close_in"])
            hs.mid_abs += s["mid_abs"]
            hs.mid_bias += s["mid_bias"]
            hs.width_sum += s["width"]
            hs.extra_pad += s["extra_pad"]
            hs.pierce_hi += int(s["pierce_hi"])
            hs.pierce_lo += int(s["pierce_lo"])
            kk = snap.kind.value
            kh = by_kind_h[kk][h]
            kh.n += 1
            kh.contain += int(s["contain"])
            kh.close_in += int(s["close_in"])
            kh.mid_abs += s["mid_abs"]
            kh.mid_bias += s["mid_bias"]
            kh.width_sum += s["width"]
            kh.extra_pad += s["extra_pad"]
            kh.pierce_hi += int(s["pierce_hi"])
            kh.pierce_lo += int(s["pierce_lo"])

    def pack(hs: HorStat) -> dict[str, Any]:
        n = max(hs.n, 1)
        return {
            "n": hs.n,
            "contain_pct": round(hs.contain / n, 4),
            "close_in_pct": round(hs.close_in / n, 4),
            "mid_mae": round(hs.mid_abs / n, 3),
            "mid_bias": round(hs.mid_bias / n, 3),
            "avg_width": round(hs.width_sum / n, 2),
            "avg_extra_pad": round(hs.extra_pad / n, 3),
            "pierce_hi_pct": round(hs.pierce_hi / n, 4),
            "pierce_lo_pct": round(hs.pierce_lo / n, 4),
        }

    overall = {str(h): pack(by_h[h]) for h in horizons}
    by_kind = {
        k: {str(h): pack(v[h]) for h in horizons}
        for k, v in by_kind_h.items()
    }
    return {"overall": overall, "by_kind": by_kind}


def suggest_calib(report: dict[str, Any]) -> PredCalib:
    """
    Heuristic from OOS stats:
    - low containment / high extra_pad → widen pad_scale
    - large |mid_bias| growing with h → shrink slope for forward bars
    - very high containment + fat width → slightly tighten pad
    """
    overall = report["overall"]
    # use h=3 and h=6 as anchors
    h3 = overall.get("3") or overall.get("2") or next(iter(overall.values()))
    h6 = overall.get("6") or h3
    contain3 = float(h3["contain_pct"])
    contain6 = float(h6["contain_pct"])
    extra3 = float(h3["avg_extra_pad"])
    mae3 = float(h3["mid_mae"])
    mae6 = float(h6["mid_mae"])
    width3 = max(float(h3["avg_width"]), 1.0)

    pad_scale = 1.0
    # target ~80% containment at h=3
    if contain3 < 0.70:
        pad_scale = 1.0 + min(0.55, (0.80 - contain3) * 1.2 + extra3 / width3 * 0.5)
    elif contain3 < 0.80:
        pad_scale = 1.0 + min(0.30, (0.80 - contain3) * 0.9 + extra3 / width3 * 0.35)
    elif contain3 > 0.92 and extra3 < 1.0:
        pad_scale = max(0.85, 1.0 - (contain3 - 0.90) * 0.8)

    # slope shrink: if MAE grows a lot with horizon, damp extrapolation
    slope_shrink = 1.0
    if mae6 > mae3 * 1.25 and mae6 > 4.0:
        # stronger damp for longer horizon
        slope_shrink = max(0.55, 1.0 - min(0.40, (mae6 - mae3) / max(mae3, 1.0) * 0.35))
    elif mae6 > 8.0:
        slope_shrink = 0.75

    # per-horizon shrink curve (closer bars less shrink)
    shrink_by_h = {
        "1": round(min(1.0, slope_shrink + 0.15), 3),
        "2": round(min(1.0, slope_shrink + 0.08), 3),
        "3": round(slope_shrink, 3),
        "4": round(max(0.50, slope_shrink - 0.05), 3),
        "6": round(max(0.45, slope_shrink - 0.10), 3),
    }

    return PredCalib(
        pad_scale=round(pad_scale, 3),
        slope_shrink=round(slope_shrink, 3),
        shrink_by_h=shrink_by_h,
        target_contain_h3=0.80,
        notes=f"from contain3={contain3:.3f} contain6={contain6:.3f} mae3={mae3:.2f} mae6={mae6:.2f} extra3={extra3:.2f}",
    )


def main() -> None:
    rows = load_stored_candles("XAU-USDT-SWAP", "1H")
    if len(rows) < 200:
        raise SystemExit(f"need stored 1H candles, got {len(rows)}")
    # recent ~2 months 1H for speed + relevance
    tail = rows[-1500:] if len(rows) > 1500 else rows
    print(f"eval bars={len(tail)} (from {len(rows)} stored)", flush=True)

    base = walk_eval(tail, step=8)
    calib = suggest_calib(base)
    tuned = walk_eval(tail, step=8, calib=calib)

    out = {
        "bars": len(tail),
        "baseline": base,
        "suggested_calib": asdict(calib),
        "after_calib": tuned,
    }
    path = app_root() / "runs" / "pred_vs_reality.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    save_calib(calib)

    def line(tag: str, rep: dict[str, Any]) -> None:
        o = rep["overall"]
        parts = []
        for h in ("1", "3", "6"):
            if h not in o:
                continue
            x = o[h]
            parts.append(
                f"h{h}: contain={x['contain_pct']:.1%} mae={x['mid_mae']:.1f} "
                f"extra={x['avg_extra_pad']:.1f} bias={x['mid_bias']:+.1f}"
            )
        print(f"[{tag}] " + " | ".join(parts))

    line("baseline", base)
    print(f"[calib] pad_scale={calib.pad_scale} slope_shrink={calib.slope_shrink} {calib.notes}")
    line("tuned   ", tuned)
    print(f"wrote {path}")
    print(f"calib -> {app_root() / 'runs' / 'pred_calib.json'}")


if __name__ == "__main__":
    main()
