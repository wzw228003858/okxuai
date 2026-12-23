"""Predict and track structure state on 1H (optional 15m assist)."""
from __future__ import annotations

import time
from typing import Any, Optional

from .box import Box, box_price_nested, drop_outer_containers, prune_overlapping_boxes
from .box_channel import scan_boxes_channel
from .box_v2 import _window_er, find_swings, scan_boxes_v2, swing_has_rejection
from .structure import (
    DEFAULT_CURVE_SPLIT,
    MID_MAX,
    TIGHT_MAX,
    StructureKind,
    StructureState,
    classify_dense_tier,
    label_detail,
    set_dense_thresholds,
    stamp_subkind,
)
from .structure_gates import (
    classify_session,
    session_break_rules,
)
from .structure_handover import clip_segment_time_overlaps

# XAU 1H: |slope| pts/bar. Above this is a crash/spike leg, not a channel.
MAX_CHANNEL_SLOPE = 0.55
# tip steep grind: allow steeper rails so vertical climbs don't paint as flat boxes
TIP_STEEP_MAX_SLOPE = 2.20
RUNAWAY_OUTSIDE_FRAC = 0.10
RUNAWAY_OUTSIDE_MIN = 5.0


def _clamp_channel_slope(s: float, *, tip_steep: bool = False) -> float:
    cap = float(TIP_STEEP_MAX_SLOPE if tip_steep else MAX_CHANNEL_SLOPE)
    if s > cap:
        return cap
    if s < -cap:
        return -cap
    return float(s)


def _runaway_outside(state: StructureState, *, px: float) -> bool:
    """True when close has left the living envelope — steep rails often 'fly away'."""
    if not state.kind.is_tradable:
        return False
    lo, hi = float(state.pred_low), float(state.pred_high)
    if hi <= lo:
        return True
    pad = max((hi - lo) * RUNAWAY_OUTSIDE_FRAC, RUNAWAY_OUTSIDE_MIN)
    return px > hi + pad or px < lo - pad


def suppress_outer_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Chart helper: never paint 窗体套窗体 / 大包小.
    Drop the outer when an inner tradable segment is time+price nested.
    """
    if len(segments) <= 1:
        return list(segments)
    drop: set[int] = set()
    for i, a in enumerate(segments):
        if not a.get("tradable", True):
            continue
        try:
            alo, ahi = float(a["low"]), float(a["high"])
            at0, at1 = int(a["time_start"]), int(a["time_end"])
        except Exception:
            continue
        aw = ahi - alo
        if aw <= 1e-9:
            continue
        a_dense = str(a.get("kind") or "").startswith("dense")
        for j, b in enumerate(segments):
            if i == j or not b.get("tradable", True):
                continue
            try:
                blo, bhi = float(b["low"]), float(b["high"])
                bt0, bt1 = int(b["time_start"]), int(b["time_end"])
            except Exception:
                continue
            # b time fully inside a (allow 1 bar seam)
            if bt0 < at0 - 1800 or bt1 > at1 + 1800:
                continue
            # b price inside a
            if not (blo >= alo - 3.0 and bhi <= ahi + 3.0):
                continue
            bw = bhi - blo
            b_dense = str(b.get("kind") or "").startswith("dense")
            # classic: smaller/narrower inner → drop outer
            if bw > 1e-9 and bw < aw * 0.95:
                drop.add(i)
                break
            # dense-in-dense even if similar width: keep the later/shorter one
            if a_dense and b_dense and (bt1 - bt0) < (at1 - at0) * 0.90:
                drop.add(i)
                break
            # holefill outer always yields to any nested real structure
            if str(a.get("structure_id") or "").startswith("holefill") and (
                bt1 - bt0
            ) < (at1 - at0):
                drop.add(i)
                break
    return [s for i, s in enumerate(segments) if i not in drop]


def filter_dense_without_edge_touches(
    segments: list[dict[str, Any]],
    rows: list[list[str]],
    *,
    allow_convert: bool = False,
) -> list[dict[str, Any]]:
    """
    Drop 窗体 whose rails were never tagged by K-lines in the segment.
    Floating artificial boxes are invalid.

    Correctness-first default: drop only (allow_convert=False).
    Legacy convert path kept for experiments / old smokes.
    """
    if not segments or not rows:
        return list(segments)
    ts_idx = {int(r[0]) // 1000: j for j, r in enumerate(rows)}
    out: list[dict[str, Any]] = []
    for s in segments:
        kind = str(s.get("kind") or "")
        if not kind.startswith("dense") or not s.get("tradable", True):
            out.append(s)
            continue
        try:
            t0, t1 = int(s["time_start"]), int(s["time_end"])
            lo, hi = float(s["low"]), float(s["high"])
        except Exception:
            out.append(s)
            continue
        # map to indices
        i0 = ts_idx.get(t0)
        i1 = ts_idx.get(t1)
        if i0 is None or i1 is None:
            # nearest
            i0 = min(range(len(rows)), key=lambda j: abs(int(rows[j][0]) // 1000 - t0))
            i1 = min(range(len(rows)), key=lambda j: abs(int(rows[j][0]) // 1000 - t1))
        if i1 < i0:
            i0, i1 = i1, i0
        bars = i1 - i0 + 1
        # 窗体最低标准：上下沿各至少碰 1 次（极值定界天然满足；人造悬空框 bot/top=0 会被踢）
        need = 1
        ok, why = _dense_both_edges_ok(rows, i0, i1, lo, hi, min_each=need, touch_tol=0.14)
        if ok:
            s = dict(s)
            s["note"] = (s.get("note") or "") + f"|{why}"
            out.append(s)
            continue
        if not allow_convert:
            # refuse floating/one-sided dense — blank is better than a bad 窗体
            continue
        # convert to tip structure on this window (prefer channel) — legacy
        tip = _soft_channel(
            rows[: i1 + 1], i1, use_15m=False, lookback=max(8, min(24, bars)), tip_mode=True
        )
        if tip is None:
            tip = _force_envelope(rows[: i1 + 1], i1, use_15m=False, lookback=min(12, max(6, bars)))
        if tip is None or not tip.kind.is_tradable:
            continue  # drop invalid floating dense
        tip.start_i = i0
        tip.detect_i = max(i0, i1 - 2)
        tip.end_i = i1 + 1
        if tip.kind.is_channel and tip.anchor_i >= 0:
            tip.anchor_i = i1
            tip.refresh_pred_at(i1)
        tip.note = (tip.note or "") + f"|edge_filter:{why}"
        tip = _finalize(tip)
        # if still dense, must pass the SAME edge rule as the filter
        if tip.kind.is_dense:
            ok2, why2 = _dense_both_edges_ok(
                rows,
                i0,
                i1,
                float(tip.pred_low),
                float(tip.pred_high),
                min_each=need,
                touch_tol=0.14,
            )
            if not ok2:
                continue
            tip.note = (tip.note or "") + f"|{why2}"
        fill = _segment_dict_from_state(tip, rows, i1, time_start=t0, time_end=t1)
        fill["structure_id"] = f"edgefix:{i0}:{i1}:{tip.kind.value}"
        fill["note"] = tip.note
        fill["confirmed"] = True
        out.append(fill)
    return out


_FAKE_FILL_PREFIXES = ("holefill:", "covfill:", "edgefix:")


def collect_time_gaps(
    segments: list[dict[str, Any]],
    rows: list[list[str]],
    *,
    walk_start_i: int = 60,
    min_gap_sec: int = 3600,
) -> list[dict[str, Any]]:
    """
    Uncovered intervals after walk_start → tip. Chart may leave these blank
    (correctness-first); gaps are metadata, not invented structures.
    """
    if not rows or len(rows) <= walk_start_i + 1:
        return []
    tip_i = len(rows) - 1
    start_t = int(rows[min(walk_start_i, tip_i)][0]) // 1000
    tip_t = int(rows[tip_i][0]) // 1000
    segs = [
        s
        for s in segments
        if s.get("tradable", True) and str(s.get("kind") or "") not in ("transition", "halt", "gap")
    ]
    intervals: list[tuple[int, int]] = []
    for s in segs:
        try:
            a, b = int(s["time_start"]), int(s["time_end"])
        except Exception:
            continue
        if b > a:
            intervals.append((a, b))
    intervals.sort()
    merged: list[tuple[int, int]] = []
    for a, b in intervals:
        if not merged or a > merged[-1][1] + 1800:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
    gaps: list[dict[str, Any]] = []
    cursor = start_t
    for a, b in merged:
        if a > cursor + min_gap_sec:
            gaps.append(
                {
                    "kind": "gap",
                    "box_type": "gap",
                    "time_start": cursor,
                    "time_end": a,
                    "tradable": False,
                    "confirmed": False,
                    "label": "空窗",
                }
            )
        cursor = max(cursor, b)
    if tip_t > cursor + min_gap_sec:
        gaps.append(
            {
                "kind": "gap",
                "box_type": "gap",
                "time_start": cursor,
                "time_end": tip_t,
                "tradable": False,
                "confirmed": False,
                "label": "空窗",
            }
        )
    return gaps


def finalize_chart_segments(
    segments: list[dict[str, Any]],
    rows: list[list[str]],
    *,
    walk_start_i: int = 60,
    min_bars: int = 4,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Correctness-first chart post-process:
    - strip invented holefill/covfill/edgefix patches
    - drop short fragments that cannot form a reliable 窗体/通道
    - dense must touch both rails; directional grind → drop dense (not auto-patch)
    - channel must be directional with real slant
    - suppress nested outers + clip overlaps
    - return (clean_segments, gaps) — gaps stay blank on chart
    """
    if not rows:
        return [], []
    ts_idx = {int(r[0]) // 1000: j for j, r in enumerate(rows)}

    def _idx(ts: int) -> int:
        hit = ts_idx.get(ts)
        if hit is not None:
            return hit
        return min(range(len(rows)), key=lambda j: abs(int(rows[j][0]) // 1000 - ts))

    cleaned: list[dict[str, Any]] = []
    for s in segments:
        if not s.get("tradable", True):
            continue
        kind = str(s.get("kind") or "")
        if kind in ("transition", "halt", "gap"):
            continue
        sid = str(s.get("structure_id") or "")
        if any(sid.startswith(p) for p in _FAKE_FILL_PREFIXES):
            continue
        try:
            t0, t1 = int(s["time_start"]), int(s["time_end"])
            lo, hi = float(s["low"]), float(s["high"])
        except Exception:
            continue
        if t1 <= t0:
            continue
        i0, i1 = _idx(t0), _idx(t1)
        if i1 < i0:
            i0, i1 = i1, i0
        bars = i1 - i0 + 1
        if bars < int(min_bars):
            continue
        w = hi - lo
        if w < 2.0:
            continue
        note0 = str(s.get("note") or "")
        # last-resort horizontal force_dense is invent-to-cover — refuse on chart
        # force_channel may still be a real slant grind (tip overlay / fallback)
        if "force_dense" in note0:
            continue
        entry = dict(s)
        if kind.startswith("dense"):
            # sideways only — diagonal grind is not a 窗体
            grind, gwhy = _window_is_directional_grind(rows, i0, i1, width=w)
            if grind:
                continue
            ok, why = _dense_both_edges_ok(rows, i0, i1, lo, hi, min_each=1, touch_tol=0.14)
            if not ok:
                continue
            # force horizontal rails for paint
            entry["rail_start"] = [round(lo, 1), round(hi, 1)]
            entry["rail_end"] = [round(lo, 1), round(hi, 1)]
            entry["note"] = (entry.get("note") or "") + f"|chart_ok:{why}"
            entry.pop("slope_low", None)
            entry.pop("slope_high", None)
        elif kind.startswith("channel"):
            rs = entry.get("rail_start")
            re = entry.get("rail_end")
            if not (isinstance(rs, (list, tuple)) and isinstance(re, (list, tuple)) and len(rs) >= 2 and len(re) >= 2):
                continue
            mid0 = (float(rs[0]) + float(rs[1])) / 2.0
            mid1 = (float(re[0]) + float(re[1])) / 2.0
            slope = float(entry.get("slope_low") or entry.get("slope_high") or ((mid1 - mid0) / max(bars, 1)))
            ok_ch, why_ch = _channel_is_directional(rows, i0, i1, slope=slope, width=w)
            if not ok_ch:
                continue
            # require visible slant (not a flat fake channel)
            if abs(mid1 - mid0) < max(w * 0.12, 3.0) and abs(slope) < 0.05:
                continue
            entry["note"] = (entry.get("note") or "") + f"|chart_ok:{why_ch}"
        else:
            continue
        cleaned.append(entry)

    cleaned = filter_dense_without_edge_touches(cleaned, rows, allow_convert=False)
    cleaned = suppress_outer_segments(cleaned)
    cleaned = clip_segment_time_overlaps(cleaned)
    cleaned = suppress_outer_segments(cleaned)
    gaps = collect_time_gaps(cleaned, rows, walk_start_i=walk_start_i)
    return cleaned, gaps


def ensure_coverage_dense_fills(
    segments: list[dict[str, Any]],
    rows: list[list[str]],
    *,
    walk_start_i: int = 60,
) -> list[dict[str, Any]]:
    """
    Last-resort: any remaining time hole gets a true min/max 窗体.
    Extremal rails are always touched by the defining bars (need=1).
    """
    if len(rows) <= walk_start_i + 2:
        return list(segments)
    segs = [
        dict(s)
        for s in segments
        if s.get("tradable", True) and s.get("kind") not in ("transition", "halt", "gap")
    ]
    segs.sort(key=lambda s: (int(s.get("time_start") or 0), int(s.get("time_end") or 0)))
    tip_i = len(rows) - 1
    tip_t = int(rows[tip_i][0]) // 1000
    start_t = int(rows[min(walk_start_i, tip_i)][0]) // 1000

    intervals: list[tuple[int, int]] = []
    for s in segs:
        try:
            a, b = int(s["time_start"]), int(s["time_end"])
        except Exception:
            continue
        if b > a:
            intervals.append((a, b))
    intervals.sort()
    merged: list[tuple[int, int]] = []
    for a, b in intervals:
        if not merged or a > merged[-1][1] + 1800:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))

    def _idx_for_ts(ts: int, *, lo: int = 0) -> int:
        best = lo
        for j in range(lo, len(rows)):
            t = int(rows[j][0]) // 1000
            if t <= ts:
                best = j
            else:
                break
        return best

    fills: list[dict[str, Any]] = []
    cursor = start_t
    holes: list[tuple[int, int]] = []
    for a, b in merged:
        if a > cursor + 1800:
            holes.append((cursor, a))
        cursor = max(cursor, b)
    if tip_t > cursor + 1800:
        holes.append((cursor, tip_t))

    for h0, h1 in holes:
        i0 = _idx_for_ts(h0) + 1
        i1 = _idx_for_ts(h1 - 1, lo=i0)
        if i1 < i0:
            continue
        # chunk long holes
        cur0 = i0
        while cur0 <= i1:
            cur1 = min(i1, cur0 + 13)
            hi = max(float(rows[j][2]) for j in range(cur0, cur1 + 1))
            lo = min(float(rows[j][3]) for j in range(cur0, cur1 + 1))
            # keep true extrema so upper/lower rails are always tagged by defining bars
            if hi - lo < 1e-6:
                mid = float(rows[cur1][4])
                hi, lo = mid + 3.0, mid - 3.0
            w = hi - lo
            kind = classify_dense_tier(min(max(w, 6.0), float(MID_MAX) * 1.2))
            if kind == StructureKind.DENSE_WIDE:
                kind = StructureKind.DENSE_MID
            tip = _finalize(
                StructureState(
                    kind=kind,
                    pred_low=round(lo, 1),
                    pred_high=round(hi, 1),
                    pred_mid=round((lo + hi) / 2.0, 1),
                    start_i=cur0,
                    detect_i=max(cur0, cur1 - 2),
                    end_i=cur1 + 1,
                    init_low=round(lo, 1),
                    init_high=round(hi, 1),
                    use_15m_assist=False,
                    assist_confirmed=True,
                    updated_at=time.time(),
                    note=f"coverage_fill|dense w={w:.1f}",
                )
            )
            t_a = int(rows[cur0][0]) // 1000
            t_b = int(rows[cur1][0]) // 1000
            fill = _segment_dict_from_state(tip, rows, cur1, time_start=t_a, time_end=t_b)
            fill["structure_id"] = f"covfill:{cur0}:{cur1}"
            fill["note"] = tip.note
            fill["confirmed"] = True
            fills.append(fill)
            cur0 = cur1 + 1

    out = list(segs) + fills
    out.sort(key=lambda s: (int(s.get("time_start") or 0), int(s.get("time_end") or 0)))
    return out


def _segment_dict_from_state(
    st: StructureState,
    rows: list[list[str]],
    i: int,
    *,
    time_start: Optional[int] = None,
    time_end: Optional[int] = None,
) -> dict[str, Any]:
    """Build a chart segment dict that covers [time_start, time_end] (sec)."""
    i0 = max(0, st.start_i if st.start_i >= 0 else i)
    i0 = min(i0, i)
    t0 = time_start if time_start is not None else int(rows[i0][0]) // 1000
    t1 = time_end if time_end is not None else int(rows[i][0]) // 1000
    entry: dict[str, Any] = {
        "kind": st.kind.value,
        "label": label_detail(st) if st.kind.is_tradable else st.kind.label_zh,
        "subkind": st.subkind,
        "curve": st.curve,
        "low": st.pred_low,
        "high": st.pred_high,
        "mid": st.pred_mid,
        "start_i": st.start_i,
        "detect_i": st.detect_i,
        "end_i": i + 1,
        "time_start": t0,
        "time_end": t1,
        "confirmed": not bool(st.pending_break_side),
        "structure_id": st.structure_id or f"seg:{st.kind.value}:{i0}:{i}",
        "tradable": st.kind.is_tradable,
        "note": st.note or "",
    }
    if st.kind.is_channel and st.anchor_i >= 0:
        lo0, hi0 = st.bounds_at(i0)
        lo1, hi1 = st.bounds_at(i)
        entry["rail_start"] = [round(lo0, 1), round(hi0, 1)]
        entry["rail_end"] = [round(lo1, 1), round(hi1, 1)]
        entry["slope_low"] = st.slope_low
        entry["slope_high"] = st.slope_high
        entry["anchor_i"] = st.anchor_i
        entry["init_low"] = st.init_low
        entry["init_high"] = st.init_high
        entry["low"] = round(lo1, 1)
        entry["high"] = round(hi1, 1)
        entry["mid"] = round((lo1 + hi1) / 2.0, 1)
    elif st.kind.is_dense:
        entry["rail_start"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
        entry["rail_end"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
    return entry


def fill_segment_time_holes(
    segments: list[dict[str, Any]],
    rows: list[list[str]],
    *,
    use_15m: bool = False,
    walk_start_i: int = 60,
) -> list[dict[str, Any]]:
    """
    Ensure every bar from walk_start_i → tip sits in a tradable segment.
    Fills time gaps with tip provisional (窗体/通道) — never leave empty chart windows.
    """
    if len(rows) <= walk_start_i + 2:
        return list(segments)
    segs = [
        dict(s)
        for s in segments
        if s.get("tradable", True) and s.get("kind") not in ("transition", "halt", "gap")
    ]
    segs.sort(key=lambda s: (int(s.get("time_start") or 0), int(s.get("time_end") or 0)))

    def _idx_for_ts(ts: int, *, lo: int = 0) -> int:
        best = lo
        for j in range(lo, len(rows)):
            t = int(rows[j][0]) // 1000
            if t <= ts:
                best = j
            else:
                break
        return best

    fills: list[dict[str, Any]] = []
    tip_i = len(rows) - 1
    tip_t = int(rows[tip_i][0]) // 1000
    start_t = int(rows[min(walk_start_i, tip_i)][0]) // 1000

    # build ordered coverage intervals
    intervals: list[tuple[int, int]] = []
    for s in segs:
        try:
            a, b = int(s["time_start"]), int(s["time_end"])
        except Exception:
            continue
        if b > a:
            intervals.append((a, b))
    # merge overlapping
    intervals.sort()
    merged: list[tuple[int, int]] = []
    for a, b in intervals:
        if not merged or a > merged[-1][1] + 1800:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))

    holes: list[tuple[int, int]] = []
    cursor = start_t
    for a, b in merged:
        if a > cursor + 1800:
            holes.append((cursor, a))
        cursor = max(cursor, b)
    if tip_t > cursor + 1800:
        holes.append((cursor, tip_t))

    for h0, h1 in holes:
        # exclusive of endpoints that already belong to neighbors
        i0 = _idx_for_ts(h0) + 1
        i1 = _idx_for_ts(h1 - 1, lo=i0)
        if i1 < i0:
            continue
        # Split long/wide holes — one mega 窗体套住整段斜涨 = 错；优先通道或分段窗体
        chunks: list[tuple[int, int]] = []
        max_span = 14
        cur0 = i0
        while cur0 <= i1:
            cur1 = min(i1, cur0 + max_span - 1)
            chunks.append((cur0, cur1))
            cur0 = cur1 + 1
        for c0, c1 in chunks:
            hi = max(float(rows[j][2]) for j in range(c0, c1 + 1))
            lo = min(float(rows[j][3]) for j in range(c0, c1 + 1))
            w = hi - lo
            # 过窄不做假扩边（会悬空上下沿）；交给通道/force
            if w < 6.0:
                tip = _soft_channel(
                    rows[: c1 + 1],
                    c1,
                    use_15m=use_15m,
                    lookback=max(8, c1 - c0 + 1),
                    tip_mode=True,
                )
                if tip is None:
                    tip = _force_envelope(
                        rows[: c1 + 1], c1, use_15m=use_15m, lookback=min(12, max(6, c1 - c0 + 1))
                    )
                if tip is not None and tip.kind.is_tradable:
                    tip.start_i = c0
                    tip.detect_i = max(c0, c1 - 2)
                    tip.end_i = c1 + 1
                    tip.note = (tip.note or "") + "|hole_fill|narrow"
                    tip = _finalize(tip)
                    t_a = int(rows[c0][0]) // 1000
                    t_b = int(rows[c1][0]) // 1000
                    fill = _segment_dict_from_state(tip, rows, c1, time_start=t_a, time_end=t_b)
                    fill["structure_id"] = f"holefill:{c0}:{c1}:{tip.kind.value}"
                    fill["note"] = tip.note or "hole_fill"
                    fill["confirmed"] = True
                    fills.append(fill)
                continue
            tip: Optional[StructureState] = None
            # directional chunk → channel (not a fat horizontal 窗体)
            dir_ok, why_g = _window_is_directional_grind(rows, c0, c1, width=max(w, 1.0))
            if dir_ok or w > float(MID_MAX) * 1.05:
                lb = max(8, c1 - c0 + 1)
                tip = _soft_channel(
                    rows[: c1 + 1], c1, use_15m=use_15m, lookback=lb, tip_mode=True
                )
                if tip is None and dir_ok:
                    # mild force: only if pad stays sane
                    tip = _force_envelope(
                        rows[: c1 + 1], c1, use_15m=use_15m, lookback=min(16, lb)
                    )
                    if tip.kind.is_dense and w > float(MID_MAX):
                        tip = None
            if tip is None or not tip.kind.is_tradable:
                # 窗体必须上下沿都被碰到；人造缩框会悬空 → 禁止缩框
                ok_e, why_e = _dense_both_edges_ok(
                    rows, c0, c1, lo, hi, min_each=1 if (c1 - c0) < 6 else 2, touch_tol=0.14
                )
                if not ok_e or w > float(MID_MAX) * 1.35:
                    # one-sided / too wide → channel or short force
                    lb = max(8, c1 - c0 + 1)
                    tip = _soft_channel(
                        rows[: c1 + 1], c1, use_15m=use_15m, lookback=lb, tip_mode=True
                    )
                    if tip is None:
                        tip = _force_envelope(
                            rows[: c1 + 1], c1, use_15m=use_15m, lookback=min(12, lb)
                        )
                if tip is None or (tip.kind.is_dense and not _dense_both_edges_ok(
                    rows,
                    max(0, tip.start_i),
                    c1,
                    float(tip.pred_low),
                    float(tip.pred_high),
                    min_each=1,
                )[0]):
                    # last resort: true min/max dense only if both extrema exist as contacts
                    kind = classify_dense_tier(w)
                    if kind == StructureKind.DENSE_WIDE:
                        kind = StructureKind.DENSE_MID
                    tip = _finalize(
                        StructureState(
                            kind=kind,
                            pred_low=round(lo, 1),
                            pred_high=round(hi, 1),
                            pred_mid=round((lo + hi) / 2.0, 1),
                            start_i=c0,
                            detect_i=max(c0, c1 - 2),
                            end_i=c1 + 1,
                            init_low=round(lo, 1),
                            init_high=round(hi, 1),
                            use_15m_assist=use_15m,
                            assist_confirmed=True,
                            updated_at=time.time(),
                            note=f"hole_fill|dense w={w:.1f}|{why_e}",
                        )
                    )
                elif tip.kind.is_dense:
                    tip.note = (tip.note or "") + f"|hole_fill|{why_e}"
                    tip = _finalize(tip)
                else:
                    tip.start_i = c0
                    tip.detect_i = max(c0, c1 - 2)
                    tip.end_i = c1 + 1
                    if tip.kind.is_channel and tip.anchor_i >= 0:
                        tip.anchor_i = c1
                        tip.refresh_pred_at(c1)
                    tip.note = (tip.note or "") + "|hole_fill|no_both_edges"
                    tip = _finalize(tip)
            else:
                tip.start_i = c0
                tip.detect_i = max(c0, c1 - 2)
                tip.end_i = c1 + 1
                if tip.kind.is_channel and tip.anchor_i >= 0:
                    tip.anchor_i = c1
                    tip.refresh_pred_at(c1)
                tip.note = (tip.note or "") + f"|hole_fill|{why_g if dir_ok else 'wide'}"
                tip = _finalize(tip)
            t_a = int(rows[c0][0]) // 1000
            t_b = int(rows[c1][0]) // 1000
            fill = _segment_dict_from_state(tip, rows, c1, time_start=t_a, time_end=t_b)
            fill["structure_id"] = f"holefill:{c0}:{c1}:{tip.kind.value}"
            fill["note"] = tip.note or "hole_fill"
            fill["confirmed"] = True
            fills.append(fill)

    out = list(segs) + fills
    out.sort(key=lambda s: (int(s.get("time_start") or 0), int(s.get("time_end") or 0)))
    return out


def _atr(candles: list[list[str]], end_i: int, period: int = 14) -> float:
    if end_i < 2:
        return 1.0
    start = max(1, end_i - period)
    trs = []
    for i in range(start, end_i):
        h, l, pc = float(candles[i][2]), float(candles[i][3]), float(candles[i - 1][4])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs) if trs else 1.0


def _sid(
    kind: StructureKind,
    start_i: int,
    *,
    detect_i: int = -1,
    subkind: str = "",
) -> str:
    """
    Stable id for a living structure.

    Do NOT embed pred_low/pred_high — rails refresh every bar / refit; embedding
    bounds would churn structure_id and force flatten+reopen on every rail move.
    Kind + subkind + start/detect identity is enough for handover / hot-switch.
    """
    sk = subkind or "-"
    di = detect_i if detect_i >= 0 else start_i
    return f"{kind.value}:{sk}:{start_i}:{di}"


def _finalize(st: StructureState) -> StructureState:
    stamp_subkind(st)
    # rebuild id with subkind so mild↔steep / tier changes are distinct books
    if st.kind.is_tradable and st.start_i >= 0:
        st.structure_id = _sid(
            st.kind, st.start_i, detect_i=st.detect_i, subkind=st.subkind
        )
    return st


def _should_hot_switch(
    prev: StructureState,
    cand: StructureState,
    *,
    curve_split: float = DEFAULT_CURVE_SPLIT,
) -> bool:
    """Anytime switch when kind or subdivision changes (箱↔通道 / 缓↔陡 / 宽↔低波)."""
    if not cand.kind.is_tradable:
        return False
    if cand.kind != prev.kind:
        return True
    if (cand.subkind or "") == (prev.subkind or ""):
        return False
    # subkind-only on channel: hysteresis around curve_split to avoid flicker
    if prev.kind.is_channel and cand.kind.is_channel:
        s = abs(float(cand.slope_low or 0.0))
        split = float(curve_split)
        if prev.subkind == "mild" and cand.subkind == "steep":
            return s >= split + 0.05
        if prev.subkind == "steep" and cand.subkind == "mild":
            return s <= max(0.0, split - 0.05)
    return True


def _scan_dense(candles: list[list[str]]) -> list:
    boxes = scan_boxes_v2(
        candles,
        max_width_pct=2.5,
        max_width=50.0,
        max_er=0.32,  # was 0.40 — cut trending "ranges" mislabeled as dense_wide
        level_tol=8.0,
        min_tests_each=2,
        require_reject=True,
        min_reject_each=1,
        min_edge_buf=0.12,
        min_box_bars=8,
        break_buffer_pct=0.02,
    )
    # allow slightly thinner nested boxes (was 15)
    boxes = [b for b in boxes if b.width >= 12.0]
    boxes = drop_outer_containers(boxes)
    return prune_overlapping_boxes(boxes, prefer_inner=True)


def _scan_channels(candles: list[list[str]]) -> list:
    # Balanced fit: old rms=14 armed junk rails; rms=6 starved coverage.
    boxes = scan_boxes_channel(
        candles,
        kinds=("up", "down"),
        min_width=12.0,
        max_width=100.0,
        max_slope=MAX_CHANNEL_SLOPE,
        min_slope=0.10,
        min_pivots_each=3,
        min_box_bars=8,
        max_fit_rms=10.0,
        max_slope_diff=0.35,
        lookback_swings=10,
    )
    boxes = drop_outer_containers(boxes)
    return prune_overlapping_boxes(boxes, prefer_inner=True)


def _pick_active(boxes: list, *, prefer_channel: bool = False) -> Optional[Any]:
    alive = [b for b in boxes if not b.broken]
    if not alive:
        return None
    # prefer newest detect; among same bar prefer narrower (inner)
    alive.sort(
        key=lambda b: (
            b.detect_i if b.detect_i >= 0 else b.start_i,
            -float(b.width),
        )
    )
    return alive[-1]


def _state_contains_state(outer: StructureState, inner: StructureState, *, pad: float = 2.0) -> bool:
    """outer price envelope contains inner and is wider."""
    ow = outer.width()
    iw = inner.width()
    if ow <= 1e-9 or iw <= 1e-9:
        return False
    if iw >= ow * 0.90:
        return False
    return (
        inner.pred_low >= outer.pred_low - pad
        and inner.pred_high <= outer.pred_high + pad
    )


def _filter_cross_nested(dens: list, chans: list, i: int) -> tuple[list, list]:
    """Drop outer dense that contains a channel (or vice versa)."""
    dens2: list = []
    for d in dens:
        if d.broken:
            dens2.append(d)
            continue
        if any((not c.broken) and box_price_nested(c, d, i=i) for c in chans):
            continue
        dens2.append(d)
    chans2: list = []
    for c in chans:
        if c.broken:
            chans2.append(c)
            continue
        if any((not d.broken) and box_price_nested(d, c, i=i) for d in dens2):
            continue
        chans2.append(c)
    return dens2, chans2


def _channel_is_directional(
    candles: list[list[str]],
    start: int,
    i: int,
    *,
    slope: float,
    width: float,
) -> tuple[bool, str]:
    """
    Sideways ranges often get a noisy OLS slope → fake 通道↑·陡.
    Require real progress: ER + drift vs width; reject slope-overfit.
    """
    start = max(0, min(start, i))
    er = _window_er(candles, start, i + 1)
    c0 = float(candles[start][4])
    c1 = float(candles[i][4])
    drift = abs(c1 - c0)
    w = max(float(width), 1e-6)
    bars = max(i - start, 1)
    if er < 0.18:
        return False, f"sideways_er={er:.2f}"
    if drift < max(w * 0.28, 6.0):
        return False, f"flat_drift={drift:.1f}/w={w:.1f}"
    implied = abs(float(slope)) * bars
    if implied > drift * 1.85 + 4.0:
        return False, f"slope_overfit imp={implied:.1f}>drift={drift:.1f}"
    # sign of slope should agree with net drift
    if abs(float(slope)) >= 0.08 and drift >= 4.0:
        if float(slope) > 0 and c1 < c0 - 1.0:
            return False, "slope_sign_mismatch"
        if float(slope) < 0 and c1 > c0 + 1.0:
            return False, "slope_sign_mismatch"
    return True, f"er={er:.2f} drift={drift:.1f}"


def _window_is_directional_grind(
    candles: list[list[str]],
    start: int,
    i: int,
    *,
    width: float,
) -> tuple[bool, str]:
    """
    Diagonal climb/slide inside a min-max rectangle → channel, not 窗体.
    Used to stop soft_dense from swallowing slow trends.
    """
    start = max(0, min(start, i))
    er = _window_er(candles, start, i + 1)
    c0 = float(candles[start][4])
    c1 = float(candles[i][4])
    drift = abs(c1 - c0)
    w = max(float(width), 1e-6)
    bars = max(i - start, 1)
    slope_like = drift / bars
    if er >= 0.26 and drift >= max(w * 0.22, 5.0):
        return True, f"er={er:.2f} drift={drift:.1f}"
    if slope_like >= 0.10 and er >= 0.16 and drift >= 6.0:
        return True, f"slope_like={slope_like:.3f} er={er:.2f}"
    if w >= float(TIGHT_MAX) and drift >= max(w * 0.32, 10.0) and er >= 0.14:
        return True, f"wide_grind drift={drift:.1f}/w={w:.1f}"
    return False, f"er={er:.2f} drift={drift:.1f}"


def _dense_edge_touches(
    candles: list[list[str]],
    start: int,
    i: int,
    lo: float,
    hi: float,
    *,
    touch_tol: float = 0.12,
) -> tuple[int, int]:
    """Count bars that tag the upper / lower rail (within band)."""
    start = max(0, min(start, i))
    w = max(float(hi) - float(lo), 1e-6)
    band = max(w * float(touch_tol), 1.2)
    up = dn = 0
    for j in range(start, i + 1):
        h = float(candles[j][2])
        l = float(candles[j][3])
        if h >= float(hi) - band:
            up += 1
        if l <= float(lo) + band:
            dn += 1
    return up, dn


def _dense_both_edges_ok(
    candles: list[list[str]],
    start: int,
    i: int,
    lo: float,
    hi: float,
    *,
    min_each: int = 1,
    touch_tol: float = 0.12,
) -> tuple[bool, str]:
    """
    窗体定义：上下沿都要被 K 线碰过（进出/震荡触轨）.
    只蹭一侧 → 不是窗体（更像通道或单边突破）.
    """
    up, dn = _dense_edge_touches(
        candles, start, i, lo, hi, touch_tol=touch_tol
    )
    need = max(1, int(min_each))
    if up < need or dn < need:
        return False, f"edge_touch up={up} dn={dn} need={need}"
    return True, f"edge_touch up={up} dn={dn}"


def _soft_dense(
    candles: list[list[str]],
    i: int,
    *,
    use_15m: bool,
    lookback: int = 14,
    tip_mode: bool = False,
) -> Optional[StructureState]:
    """Provisional dense from recent range when formal scanners miss (coverage fill)."""
    if i < lookback + 2:
        return None
    start = i - lookback + 1
    window = candles[start : i + 1]
    hi = max(float(c[2]) for c in window)
    lo = min(float(c[3]) for c in window)
    width = hi - lo
    px = float(candles[i][4])
    # tip_mode: short window on live tip — allow wider than mid_max but not runaway
    max_w = max(float(MID_MAX) * 1.35, px * 0.015) if tip_mode else float(MID_MAX)
    if width < 6.0 or width > max_w:
        return None
    er = _window_er(candles, start, i + 1)
    # tip sideways only — directional grind must become channel
    er_cap = 0.32 if tip_mode else 0.28
    if er > er_cap:
        return None
    dir_ok, why_dir = _window_is_directional_grind(candles, start, i, width=width)
    if dir_ok:
        return None
    # tip_mode: also refuse if ~20-bar context is grind (short lb can look flat)
    if tip_mode:
        ctx_start = max(0, i - 20)
        ctx_hi = max(float(candles[j][2]) for j in range(ctx_start, i + 1))
        ctx_lo = min(float(candles[j][3]) for j in range(ctx_start, i + 1))
        ctx_w = max(ctx_hi - ctx_lo, 1.0)
        if _window_is_directional_grind(candles, ctx_start, i, width=ctx_w)[0]:
            return None
    # 上下沿都要被碰到，否则不是窗体
    bars = i - start + 1
    need = 1 if (tip_mode and bars < 10) else 2
    ok_e, why_e = _dense_both_edges_ok(
        candles, start, i, lo, hi, min_each=need, touch_tol=0.14
    )
    if not ok_e:
        return None
    kind = classify_dense_tier(width)
    # tip can keep mid even if width slightly over formal mid_max
    if kind == StructureKind.DENSE_WIDE:
        if tip_mode and width <= max_w:
            kind = StructureKind.DENSE_MID
        else:
            return None
    return _finalize(
        StructureState(
            kind=kind,
            pred_low=round(lo, 1),
            pred_high=round(hi, 1),
            pred_mid=round((lo + hi) / 2.0, 1),
            start_i=start,
            detect_i=max(start + 2, i - 2),
            end_i=i + 1,
            init_low=round(lo, 1),
            init_high=round(hi, 1),
            use_15m_assist=use_15m,
            assist_confirmed=True,
            updated_at=time.time(),
            note=(
                f"{'tip_lock|' if tip_mode else ''}soft_dense w={width:.1f} er={er:.2f}|{why_e}"
            ),
        )
    )


def _soft_channel(
    candles: list[list[str]],
    i: int,
    *,
    use_15m: bool,
    lookback: int = 16,
    tip_mode: bool = False,
) -> Optional[StructureState]:
    """
    Tip provisional channel: OLS mid-line + high/low residual envelope.
    Used when formal channel scanner has no living box on the latest bars.
    """
    if i < lookback + 5:
        return None
    start = i - lookback + 1
    xs = [float(j) for j in range(start, i + 1)]
    closes = [float(candles[j][4]) for j in range(start, i + 1)]
    highs = [float(candles[j][2]) for j in range(start, i + 1)]
    lows = [float(candles[j][3]) for j in range(start, i + 1)]
    n = len(xs)
    mx = sum(xs) / n
    my = sum(closes) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var < 1e-9:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, closes))
    raw_slope = cov / var
    # Steep grind: tip_mode builds capped-slope channel from recent residuals
    # instead of rejecting → horizontal force_dense (false 窗体).
    steep_grind = abs(raw_slope) > float(MAX_CHANNEL_SLOPE) * 1.20
    if steep_grind and not tip_mode:
        return None
    # tip steep: keep more of raw slope so rails follow the climb (not a stub box)
    slope = _clamp_channel_slope(raw_slope * 0.90, tip_steep=bool(tip_mode and steep_grind))
    min_slope = 0.06 if tip_mode else 0.10
    if abs(slope) < min_slope:
        return None
    intercept = my - slope * mx
    mid_at = [slope * x + intercept for x in xs]
    if steep_grind:
        cut = max(4, n // 2)
        up_res = max(h - m for h, m in zip(highs[-cut:], mid_at[-cut:]))
        dn_res = max(m - l for l, m in zip(lows[-cut:], mid_at[-cut:]))
        pad = max(up_res, dn_res, 4.0) * 1.08
        # steeper slope → tighter pad (envelope hugs the grind)
        if tip_mode and abs(slope) > float(MAX_CHANNEL_SLOPE):
            pad = min(pad, max(10.0, abs(raw_slope) * 2.5))
        pad_cap = 22.0
        w_hi = 56.0 if tip_mode else 48.0
    else:
        up_res = max(h - m for h, m in zip(highs, mid_at))
        dn_res = max(m - l for l, m in zip(lows, mid_at))
        pad = max(up_res, dn_res, 4.0) * 1.12
        pad_cap = 28.0 if tip_mode else 40.0
        w_hi = 56.0 if tip_mode else 80.0
        if abs(raw_slope) > abs(slope) * 1.25 and pad > 16.0:
            return None
    if pad > pad_cap:
        pad = pad_cap
    lo_i = slope * float(i) + intercept - pad
    hi_i = slope * float(i) + intercept + pad
    width = hi_i - lo_i
    if width < 8.0 or width > w_hi:
        return None
    ok_dir, why_dir = _channel_is_directional(
        candles, start, i, slope=slope, width=width
    )
    if not ok_dir:
        return None
    px = closes[-1]
    edge = 3.0 if (tip_mode and steep_grind) else (2.0 if tip_mode else 1.0)
    mid_i = slope * float(i) + intercept
    if px < lo_i - edge or px > hi_i + edge:
        if tip_mode:
            # parallel-shift rails so tip sits inside (keep slope/pad)
            if px > hi_i:
                intercept += px - hi_i + 0.5
            elif px < lo_i:
                intercept -= lo_i - px + 0.5
            mid_i = slope * float(i) + intercept
            lo_i = mid_i - pad
            hi_i = mid_i + pad
            width = hi_i - lo_i
            if px < lo_i - 0.5 or px > hi_i + 0.5:
                return None
        else:
            return None
    kind = StructureKind.CHANNEL_UP if slope > 0 else StructureKind.CHANNEL_DOWN
    tag = "steep_grind|" if steep_grind else ""
    # init_* MUST be rails at anchor_i (tip). bounds_at projects with slope*(i-anchor).
    # (Previously stored start rails here → tip bounds_at returned start box = miss tip.)
    st = StructureState(
        kind=kind,
        pred_low=round(lo_i, 1),
        pred_high=round(hi_i, 1),
        pred_mid=round((lo_i + hi_i) / 2.0, 1),
        slope_low=float(slope),
        slope_high=float(slope),
        anchor_i=i,
        init_low=round(lo_i, 1),
        init_high=round(hi_i, 1),
        start_i=start,
        detect_i=max(start + 3, i - 2),
        end_i=i + 1,
        use_15m_assist=use_15m,
        assist_confirmed=True,
        updated_at=time.time(),
        note=f"tip_lock|soft_channel|{tag}slope={slope:.3f} pad={pad:.1f}|{why_dir}",
    )
    return _finalize(st)



def _force_envelope(
    candles: list[list[str]],
    i: int,
    *,
    use_15m: bool,
    lookback: int = 14,
) -> StructureState:
    """
    Absolute last resort: every bar must sit in a dense box or channel.
    Never returns transition. Prefer short lookback dense over mega-wide boxes.
    """
    for lb_try in (lookback, 10, 8, 6):
        lb = max(6, min(lb_try, i))
        start = max(0, i - lb + 1)
        highs = [float(candles[j][2]) for j in range(start, i + 1)]
        lows = [float(candles[j][3]) for j in range(start, i + 1)]
        closes = [float(candles[j][4]) for j in range(start, i + 1)]
        hi = max(highs)
        lo = min(lows)
        if hi - lo < 8.0:
            mid = (hi + lo) / 2.0
            hi, lo = mid + 4.0, mid - 4.0
        bars = max(i - start, 1)
        drift = closes[-1] - closes[0]
        slope = drift / bars
        # directional grind → channel; flat → dense
        # (allow steep raw OLS — clamp slope, pad from recent half-window)
        if abs(slope) >= 0.08 or _window_is_directional_grind(
            candles, start, i, width=max(hi - lo, 1.0)
        )[0]:
            xs = [float(j) for j in range(start, i + 1)]
            mx = sum(xs) / len(xs)
            my = sum(closes) / len(closes)
            var = sum((x - mx) ** 2 for x in xs) or 1.0
            cov = sum((x - mx) * (y - my) for x, y in zip(xs, closes))
            raw_slope = cov / var
            slope = _clamp_channel_slope(raw_slope * 0.90)
            if abs(slope) < 0.08:
                slope = _clamp_channel_slope(drift / bars)
            if abs(slope) >= 0.08:
                intercept = my - slope * mx
                mid_at = [slope * x + intercept for x in xs]
                cut = max(4, len(xs) // 2)
                pad = max(
                    max(h - m for h, m in zip(highs[-cut:], mid_at[-cut:])),
                    max(m - l for l, m in zip(lows[-cut:], mid_at[-cut:])),
                    4.0,
                ) * 1.08
                pad = min(pad, 22.0)
                lo_i = slope * float(i) + intercept - pad
                hi_i = slope * float(i) + intercept + pad
                # contain tip
                px = closes[-1]
                if px > hi_i:
                    hi_i = px + 0.5
                    lo_i = hi_i - 2 * pad
                if px < lo_i:
                    lo_i = px - 0.5
                    hi_i = lo_i + 2 * pad
                if hi_i - lo_i < 8.0:
                    mid_i = (lo_i + hi_i) / 2.0
                    lo_i, hi_i = mid_i - 4.0, mid_i + 4.0
                width_ch = hi_i - lo_i
                ok_dir, why_d = _channel_is_directional(
                    candles, start, i, slope=slope, width=width_ch
                )
                if ok_dir and width_ch <= 48.0:
                    kind = StructureKind.CHANNEL_UP if slope >= 0 else StructureKind.CHANNEL_DOWN
                    return _finalize(
                        StructureState(
                            kind=kind,
                            pred_low=round(lo_i, 1),
                            pred_high=round(hi_i, 1),
                            pred_mid=round((lo_i + hi_i) / 2.0, 1),
                            slope_low=float(slope),
                            slope_high=float(slope),
                            anchor_i=i,
                            init_low=round(lo_i, 1),
                            init_high=round(hi_i, 1),
                            start_i=start,
                            detect_i=max(start + 3, i - 2),
                            end_i=i + 1,
                            use_15m_assist=use_15m,
                            assist_confirmed=True,
                            updated_at=time.time(),
                            note=f"tip_lock|force_channel slope={slope:.3f} pad={pad:.1f}|{why_d}",
                        )
                    )
        # refuse horizontal mega-box on a directional grind
        grind, _gwhy = _window_is_directional_grind(
            candles, start, i, width=max(hi - lo, 1.0)
        )
        if grind:
            continue
        # also refuse if wider ~20-bar context is grind (short lb flat trap)
        ctx_start = max(0, i - 20)
        if ctx_start < start:
            ctx_hi = max(float(candles[j][2]) for j in range(ctx_start, i + 1))
            ctx_lo = min(float(candles[j][3]) for j in range(ctx_start, i + 1))
            if _window_is_directional_grind(
                candles, ctx_start, i, width=max(ctx_hi - ctx_lo, 1.0)
            )[0]:
                continue
        width = hi - lo
        if width > float(MID_MAX) * 1.35 and lb_try > 6:
            continue  # try shorter lookback instead of mega 窗体
        ok_e, why_e = _dense_both_edges_ok(
            candles, start, i, lo, hi, min_each=1 if lb <= 8 else 2, touch_tol=0.14
        )
        if not ok_e and lb_try > 6:
            continue
        kind = classify_dense_tier(width)
        if kind == StructureKind.DENSE_WIDE:
            kind = StructureKind.DENSE_MID
        return _finalize(
            StructureState(
                kind=kind,
                pred_low=round(lo, 1),
                pred_high=round(hi, 1),
                pred_mid=round((lo + hi) / 2.0, 1),
                start_i=start,
                detect_i=max(start + 1, i - 1),
                end_i=i + 1,
                init_low=round(lo, 1),
                init_high=round(hi, 1),
                use_15m_assist=use_15m,
                assist_confirmed=True,
                updated_at=time.time(),
                note=f"tip_lock|force_dense w={width:.1f}|{why_e}",
            )
        )
    # absolute fallback — prefer channel if wider context is grind
    start = max(0, i - 5)
    ctx_start = max(0, i - 20)
    ctx_hi = max(float(candles[j][2]) for j in range(ctx_start, i + 1))
    ctx_lo = min(float(candles[j][3]) for j in range(ctx_start, i + 1))
    ctx_w = max(ctx_hi - ctx_lo, 1.0)
    if _window_is_directional_grind(candles, ctx_start, i, width=ctx_w)[0]:
        closes = [float(candles[j][4]) for j in range(ctx_start, i + 1)]
        xs = [float(j) for j in range(ctx_start, i + 1)]
        mx = sum(xs) / len(xs)
        my = sum(closes) / len(closes)
        var = sum((x - mx) ** 2 for x in xs) or 1.0
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, closes))
        raw_slope = cov / var
        slope = _clamp_channel_slope(raw_slope * 0.90)
        if abs(slope) < 0.08:
            slope = _clamp_channel_slope((closes[-1] - closes[0]) / max(i - ctx_start, 1))
        if abs(slope) >= 0.06:
            intercept = my - slope * mx
            highs = [float(candles[j][2]) for j in range(ctx_start, i + 1)]
            lows = [float(candles[j][3]) for j in range(ctx_start, i + 1)]
            mid_at = [slope * x + intercept for x in xs]
            cut = max(4, len(xs) // 2)
            pad = max(
                max(h - m for h, m in zip(highs[-cut:], mid_at[-cut:])),
                max(m - l for l, m in zip(lows[-cut:], mid_at[-cut:])),
                4.0,
            ) * 1.08
            pad = min(pad, 22.0)
            lo_i = slope * float(i) + intercept - pad
            hi_i = slope * float(i) + intercept + pad
            px = closes[-1]
            if px > hi_i:
                intercept += px - hi_i + 0.5
            elif px < lo_i:
                intercept -= lo_i - px + 0.5
            lo_i = slope * float(i) + intercept - pad
            hi_i = slope * float(i) + intercept + pad
            kind = StructureKind.CHANNEL_UP if slope >= 0 else StructureKind.CHANNEL_DOWN
            return _finalize(
                StructureState(
                    kind=kind,
                    pred_low=round(lo_i, 1),
                    pred_high=round(hi_i, 1),
                    pred_mid=round((lo_i + hi_i) / 2.0, 1),
                    slope_low=float(slope),
                    slope_high=float(slope),
                    anchor_i=i,
                    init_low=round(lo_i, 1),
                    init_high=round(hi_i, 1),
                    start_i=ctx_start,
                    detect_i=max(ctx_start + 3, i - 2),
                    end_i=i + 1,
                    use_15m_assist=use_15m,
                    assist_confirmed=True,
                    updated_at=time.time(),
                    note=f"tip_lock|force_channel_fallback slope={slope:.3f} pad={pad:.1f}",
                )
            )
    hi = max(float(candles[j][2]) for j in range(start, i + 1))
    lo = min(float(candles[j][3]) for j in range(start, i + 1))
    if hi - lo < 8.0:
        mid = (hi + lo) / 2.0
        hi, lo = mid + 4.0, mid - 4.0
    return _finalize(
        StructureState(
            kind=StructureKind.DENSE_MID,
            pred_low=round(lo, 1),
            pred_high=round(hi, 1),
            pred_mid=round((lo + hi) / 2.0, 1),
            start_i=start,
            detect_i=i,
            end_i=i + 1,
            init_low=round(lo, 1),
            init_high=round(hi, 1),
            use_15m_assist=use_15m,
            assist_confirmed=True,
            updated_at=time.time(),
            note="tip_lock|force_dense_fallback",
        )
    )


def _tip_window_grind(candles: list[list[str]], i: int, lookback: int) -> bool:
    if i < 4 or lookback < 4:
        return False
    # match eval: start = i - lookback (look+1 bars inclusive)
    start = max(0, i - lookback)
    hi = max(float(candles[j][2]) for j in range(start, i + 1))
    lo = min(float(candles[j][3]) for j in range(start, i + 1))
    return _window_is_directional_grind(candles, start, i, width=max(hi - lo, 1.0))[0]


def _tip_provisional(
    candles: list[list[str]],
    i: int,
    *,
    use_15m: bool,
) -> StructureState:
    """Always lock tip into a dense box or channel — no empty transition.

    Prefer channel when the tip is a directional grind; dense only for sideways.
    Order matters: grind → channel first; otherwise dense first (avoid fake 通道 on range).
    """
    # 1) directional grind → prefer LONGER lookback (short lb paints a stub box on spikes)
    for lb in (24, 20, 16, 12, 10):
        if i < lb + 5:
            continue
        if not _tip_window_grind(candles, i, lb):
            continue
        ch = _soft_channel(candles, i, use_15m=use_15m, lookback=lb, tip_mode=True)
        if ch is not None:
            return ch
    # 2) sideways → dense box
    for lb in (8, 10, 12, 14, 18):
        soft = _soft_dense(candles, i, use_15m=use_15m, lookback=lb, tip_mode=True)
        if soft is not None:
            return soft
    # 3) remaining soft channel (mild slope that passed directional gate)
    for lb in (20, 16, 12, 10, 24):
        ch = _soft_channel(candles, i, use_15m=use_15m, lookback=lb, tip_mode=True)
        if ch is not None:
            return ch
    return _force_envelope(candles, i, use_15m=use_15m, lookback=min(16, max(6, i)))


def _dense_from_box(b: Any, i: int, *, use_15m: bool) -> StructureState:
    kind = classify_dense_tier(b.width)
    st = StructureState(
        kind=kind,
        pred_low=round(b.low, 1),
        pred_high=round(b.high, 1),
        pred_mid=round(b.mid, 1),
        start_i=b.start_i,
        detect_i=b.detect_i if b.detect_i >= 0 else b.start_i,
        end_i=i + 1,
        init_low=round(b.init_low or b.low, 1),
        init_high=round(b.init_high or b.high, 1),
        use_15m_assist=use_15m,
        assist_confirmed=True,
        updated_at=time.time(),
        note=f"dense w={b.width:.1f}",
    )
    return _finalize(st)


def _channel_from_box(b: Any, i: int, *, use_15m: bool) -> StructureState:
    kind = StructureKind.CHANNEL_UP if b.kind == "up" else StructureKind.CHANNEL_DOWN
    lo, hi = b.bounds_at(i)
    detect = b.detect_i if b.detect_i >= 0 else b.start_i
    # don't stretch start far before detect — old pivots extrapolate garbage rails
    start = max(int(b.start_i), int(detect) - 36)
    st = StructureState(
        kind=kind,
        pred_low=round(lo, 1),
        pred_high=round(hi, 1),
        pred_mid=round((lo + hi) / 2.0, 1),
        slope_low=_clamp_channel_slope(float(b.slope_low)),
        slope_high=_clamp_channel_slope(float(b.slope_high)),
        anchor_i=b.anchor_i if b.anchor_i >= 0 else i,
        init_low=round(b.init_low or lo, 1),
        init_high=round(b.init_high or hi, 1),
        start_i=start,
        detect_i=detect,
        end_i=i + 1,
        use_15m_assist=use_15m,
        assist_confirmed=True,
        updated_at=time.time(),
        note=f"channel slope={float(b.slope_low):.3f}",
    )
    return _finalize(st)


def _formal_channel_ok(candles: list[list[str]], b: Any, i: int) -> tuple[bool, str]:
    """Reject formal channel scans that are really sideways boxes."""
    start = max(0, int(getattr(b, "start_i", i - 16)))
    lo, hi = b.bounds_at(i)
    width = max(hi - lo, 1e-6)
    slope = float(getattr(b, "slope_low", 0.0) or 0.0)
    if abs(slope) > MAX_CHANNEL_SLOPE:
        return False, "slope_cap"
    return _channel_is_directional(candles, start, i, slope=slope, width=width)


def _refit_channel_rails(state: StructureState, candles: list[list[str]], i: int) -> bool:
    """
    Re-fit parallel OLS rails from swings in the live channel window.
    Keeps prediction from rotting after the one-shot arm-time fit.
    """
    if not state.kind.is_channel or state.anchor_i < 0 or i < 20:
        return False
    start = max(0, state.start_i if state.start_i >= 0 else i - 40)
    swings = find_swings(candles, left=2, right=2)
    confirmed = [s for s in swings if start <= s.i <= i and s.i + 2 <= i]
    lows = [(float(s.i), float(s.price)) for s in confirmed if s.kind == "L"][-8:]
    highs = [(float(s.i), float(s.price)) for s in confirmed if s.kind == "H"][-8:]
    if len(lows) < 3 or len(highs) < 3:
        return False

    def _fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
        n = len(xs)
        mx = sum(xs) / n
        my = sum(ys) / n
        var = sum((x - mx) ** 2 for x in xs)
        if var < 1e-12:
            return 0.0, my
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        s = cov / var
        return s, my - s * mx

    s_lo, _ = _fit([p[0] for p in lows], [p[1] for p in lows])
    s_hi, _ = _fit([p[0] for p in highs], [p[1] for p in highs])
    if abs(s_lo - s_hi) > 0.40:
        return False
    s = 0.5 * (s_lo + s_hi)
    # damp slope — raw swing OLS overshoots on forward bars
    s = _clamp_channel_slope(s * 0.90)
    if abs(s) > MAX_CHANNEL_SLOPE + 1e-9:
        return False
    if state.kind == StructureKind.CHANNEL_UP and not (0.08 <= s <= MAX_CHANNEL_SLOPE):
        return False
    if state.kind == StructureKind.CHANNEL_DOWN and not (-MAX_CHANNEL_SLOPE <= s <= -0.08):
        return False
    b_lo = sum(y - s * x for x, y in lows) / len(lows)
    b_hi = sum(y - s * x for x, y in highs) / len(highs)
    if b_hi <= b_lo:
        return False

    rms_l = (sum((s * x + b_lo - y) ** 2 for x, y in lows) / len(lows)) ** 0.5
    rms_h = (sum((s * x + b_hi - y) ** 2 for x, y in highs) / len(highs)) ** 0.5
    if rms_l > 7.0 or rms_h > 7.0:
        return False

    # widen rails slightly for OOS containment
    mid_b = 0.5 * (b_lo + b_hi)
    half = 0.5 * (b_hi - b_lo) * 1.10
    b_lo = mid_b - half
    b_hi = mid_b + half

    lo_i = s * float(i) + b_lo
    hi_i = s * float(i) + b_hi
    width = hi_i - lo_i
    if width < 10.0 or width > 90.0:
        return False
    # price should still be roughly inside
    px = float(candles[i][4])
    pad = width * 0.08
    if px < lo_i - pad or px > hi_i + pad:
        return False

    state.slope_low = float(s)
    state.slope_high = float(s)
    state.anchor_i = i
    state.init_low = round(lo_i, 1)
    state.init_high = round(hi_i, 1)
    state.refresh_pred_at(i)
    prev_sk = state.subkind
    stamp_subkind(state)
    # only retag id when curve band flips (mild↔steep); rail drift alone stays same id
    if prev_sk and state.subkind != prev_sk:
        state.structure_id = _sid(
            state.kind, state.start_i, detect_i=state.detect_i, subkind=state.subkind
        )
        state.note = (state.note or "") + f"|curve_shift:{prev_sk}->{state.subkind}"
    state.note = (state.note or "") + "|rail_refit"
    return True


def _break_buffer(st: StructureState) -> float:
    return max(st.width() * 0.02, 0.5)


def _pierce_side(st: StructureState, hi: float, lo: float, last: float) -> str:
    pad = _break_buffer(st)
    if hi > st.pred_high + pad or last > st.pred_high + pad:
        return "up"
    if lo < st.pred_low - pad or last < st.pred_low - pad:
        return "down"
    return ""


def _assist_break_ok(
    side: str,
    candles_15m: Optional[list[list[str]]],
    *,
    pred_low: float,
    pred_high: float,
) -> bool:
    """If 15m available, require last closed 15m close beyond rail for confirm."""
    if not candles_15m or len(candles_15m) < 3:
        return True
    c = float(candles_15m[-1][4])
    pad = max((pred_high - pred_low) * 0.015, 0.3)
    if side == "up":
        return c > pred_high + pad
    if side == "down":
        return c < pred_low - pad
    return True


def _dense_looks_like_channel(
    candles: list[list[str]],
    box: Any,
    i: int,
) -> tuple[bool, str]:
    """
    Wide / drifting horizontal boxes are often slow channels.
    Trading them as dense (fade edges) loses on one-sided grinds.
    """
    try:
        start = int(getattr(box, "start_i", max(0, i - 20)))
    except Exception:
        start = max(0, i - 20)
    start = max(0, min(start, i))
    er = _window_er(candles, start, i + 1)
    try:
        w = float(box.width)
    except Exception:
        w = abs(float(getattr(box, "high", 0)) - float(getattr(box, "low", 0)))
    c0 = float(candles[start][4])
    c1 = float(candles[i][4])
    drift = abs(c1 - c0)
    # any dense with clear directionality
    if er >= 0.28:
        return True, f"er={er:.2f}"
    # wide tier + meaningful drift along the box → channel territory
    if w >= float(MID_MAX) and (er >= 0.16 or drift >= max(w * 0.40, 12.0)):
        return True, f"wide_drift er={er:.2f} drift={drift:.1f} w={w:.1f}"
    # mid/wide with slope-like net move over span
    bars = max(i - start, 1)
    slope_like = drift / bars
    if w >= float(TIGHT_MAX) and slope_like >= 0.12 and er >= 0.18:
        return True, f"slope_like={slope_like:.3f} er={er:.2f}"
    return False, f"er={er:.2f}"


def contain_or_split_dense(
    state: StructureState,
    candles: list[list[str]],
    i: int,
) -> StructureState:
    """
    Dense box must wrap every bar in [start_i, i].
    Expand within width cap; else promote channel or tip-rediscover.
    Fixes chart walks that step>1 and skip intermediate spikes.
    """
    if not state.kind.is_dense or i < 2:
        return state
    i0 = max(0, state.start_i if state.start_i >= 0 else max(0, i - 24))
    i0 = min(i0, i)
    hi = max(float(candles[j][2]) for j in range(i0, i + 1))
    lo = min(float(candles[j][3]) for j in range(i0, i + 1))
    w = hi - lo
    max_w = float(MID_MAX) * 1.20
    dir_ok, why_g = _window_is_directional_grind(candles, i0, i, width=max(w, 1.0))
    if dir_ok:
        for lb in (12, 16, 20, 24):
            ch = _soft_channel(
                candles, i, use_15m=state.use_15m_assist, lookback=lb, tip_mode=True
            )
            if ch is not None and ch.kind.is_channel:
                ch.session = state.session
                ch.dxy_bias = state.dxy_bias
                ch.news_halt = state.news_halt
                ch.note = (ch.note or "") + f"|contain_to_channel:{why_g}"
                return ch
    if 6.0 <= w <= max_w:
        if hi > state.pred_high + 1e-9 or lo < state.pred_low - 1e-9:
            state.pred_high = round(hi, 1)
            state.pred_low = round(lo, 1)
            state.note = (state.note or "") + "|contain_expand"
        # 扩箱后仍要上下沿都有触碰，否则改通道
        ok_e, why_e = _dense_both_edges_ok(
            candles,
            i0,
            i,
            float(state.pred_low),
            float(state.pred_high),
            min_each=2 if (i - i0) >= 8 else 1,
            touch_tol=0.14,
        )
        if not ok_e:
            for lb in (12, 16, 20, 24):
                ch = _soft_channel(
                    candles, i, use_15m=state.use_15m_assist, lookback=lb, tip_mode=True
                )
                if ch is not None and ch.kind.is_channel:
                    ch.session = state.session
                    ch.dxy_bias = state.dxy_bias
                    ch.news_halt = state.news_halt
                    ch.note = (ch.note or "") + f"|no_both_edges:{why_e}"
                    return ch
            tip = _tip_provisional(candles, i, use_15m=state.use_15m_assist)
            tip.session = state.session
            tip.dxy_bias = state.dxy_bias
            tip.news_halt = state.news_halt
            tip.note = (tip.note or "") + f"|no_both_edges:{why_e}"
            return tip
        new_kind = classify_dense_tier(state.pred_high - state.pred_low)
        if new_kind != state.kind and new_kind.is_dense:
            state.kind = new_kind
            stamp_subkind(state)
            state.structure_id = _sid(
                new_kind, state.start_i, detect_i=state.detect_i, subkind=state.subkind
            )
        else:
            stamp_subkind(state)
        state.pred_mid = round((state.pred_low + state.pred_high) / 2, 1)
        state.end_i = i + 1
        state.note = (state.note or "") + f"|{why_e}"
        return state
    tip = _tip_provisional(candles, i, use_15m=state.use_15m_assist)
    tip.session = state.session
    tip.dxy_bias = state.dxy_bias
    tip.news_halt = state.news_halt
    tip.note = (tip.note or "") + f"|contain_split w={w:.1f}"
    return tip


def discover(
    candles_1h: list[list[str]],
    *,
    candles_15m: Optional[list[list[str]]] = None,
    use_15m_assist: bool = True,
    allow_soft: bool = True,
) -> StructureState:
    """Find the best current predicted structure (single active).

    Nested rule: if a smaller box/channel sits inside a larger one, keep the
    inner and suppress the outer (no large-parent display/trade).

    Peer dense vs channel: prefer channel (more specific). Reject directional
    dense_wide/mid that look like slow channels — do not fade them as boxes.

    With allow_soft (default): never returns transition once enough bars exist —
    every bar is locked into a dense box or channel.
    allow_soft=False is only for formal promotion / hot-switch probes.
    """
    if len(candles_1h) < 20:
        if len(candles_1h) >= 8:
            return _tip_provisional(
                candles_1h, len(candles_1h) - 1, use_15m=use_15m_assist
            )
        return StructureState(
            kind=StructureKind.TRANSITION,
            note="insufficient_bars",
            updated_at=time.time(),
            use_15m_assist=use_15m_assist,
        )
    i = len(candles_1h) - 1
    dens = _scan_dense(candles_1h)
    chans = _scan_channels(candles_1h)
    dens, chans = _filter_cross_nested(dens, chans, i)
    # drop sideways "channels" before picking
    chans = [
        c
        for c in chans
        if (not c.broken) and _formal_channel_ok(candles_1h, c, i)[0]
    ]
    active_d = _pick_active(dens)
    active_c = _pick_active(chans)

    chosen: Optional[StructureState] = None
    nest_note = ""
    if active_c is not None and active_d is not None:
        if box_price_nested(active_c, active_d, i=i):
            ok_c, why_c = _formal_channel_ok(candles_1h, active_c, i)
            if ok_c:
                chosen = _channel_from_box(active_c, i, use_15m=use_15m_assist)
                nest_note = "|nested_inner_of_dense"
            else:
                chosen = _dense_from_box(active_d, i, use_15m=use_15m_assist)
                nest_note = f"|range_over_fake_channel:{why_c}"
        elif box_price_nested(active_d, active_c, i=i):
            # inner dense inside channel — keep dense only if not a fake channel
            bad, why = _dense_looks_like_channel(candles_1h, active_d, i)
            ok_c, why_c = _formal_channel_ok(candles_1h, active_c, i)
            if bad and ok_c:
                chosen = _channel_from_box(active_c, i, use_15m=use_15m_assist)
                nest_note = f"|reject_inner_dense_as_channel:{why}"
            else:
                chosen = _dense_from_box(active_d, i, use_15m=use_15m_assist)
                nest_note = "|nested_inner_of_channel" if ok_c else f"|prefer_dense_range:{why_c}"
        else:
            # peer: channel only if directional; else 横盘 → dense
            ok_c, why_c = _formal_channel_ok(candles_1h, active_c, i)
            if ok_c:
                chosen = _channel_from_box(active_c, i, use_15m=use_15m_assist)
                nest_note = "|prefer_channel_over_peer_dense"
            else:
                chosen = _dense_from_box(active_d, i, use_15m=use_15m_assist)
                nest_note = f"|prefer_dense_over_flat_channel:{why_c}"
    elif active_c is not None:
        ok_c, why_c = _formal_channel_ok(candles_1h, active_c, i)
        if ok_c:
            chosen = _channel_from_box(active_c, i, use_15m=use_15m_assist)
        elif active_d is not None:
            chosen = _dense_from_box(active_d, i, use_15m=use_15m_assist)
            nest_note = f"|channel_rejected_as_range:{why_c}"
        elif allow_soft:
            # force dense tip for sideways
            tip = _tip_provisional(candles_1h, i, use_15m=use_15m_assist)
            tip.note = (tip.note or "") + f"|channel_rejected_as_range:{why_c}"
            return tip
    elif active_d is not None:
        bad, why = _dense_looks_like_channel(candles_1h, active_d, i)
        if bad:
            # directional "box" → prefer soft channel, never empty transition
            if allow_soft:
                for lb in (12, 16, 20, 24):
                    ch = _soft_channel(
                        candles_1h, i, use_15m=use_15m_assist, lookback=lb, tip_mode=True
                    )
                    if ch is not None:
                        ch.note = (ch.note or "") + f"|after_reject_dir_dense:{why}"
                        return ch
                tip = _tip_provisional(candles_1h, i, use_15m=use_15m_assist)
                tip.note = (tip.note or "") + f"|after_reject_dir_dense:{why}"
                return tip
            return StructureState(
                kind=StructureKind.TRANSITION,
                note=f"dense_rejected_directional|{why}",
                updated_at=time.time(),
                use_15m_assist=use_15m_assist,
                start_i=int(getattr(active_d, "start_i", max(0, i - 4))),
                end_i=i + 1,
                detect_i=i,
            )
        chosen = _dense_from_box(active_d, i, use_15m=use_15m_assist)

    if chosen is None:
        if allow_soft:
            tip = _tip_provisional(candles_1h, i, use_15m=use_15m_assist)
            soft = _soft_dense(candles_1h, i, use_15m=use_15m_assist)
            if soft is not None and "force_" in (tip.note or ""):
                return soft
            return tip
        return StructureState(
            kind=StructureKind.TRANSITION,
            note="no_structure",
            updated_at=time.time(),
            use_15m_assist=use_15m_assist,
            start_i=max(0, i - 4),
            end_i=i + 1,
            detect_i=i,
        )

    if nest_note:
        chosen.note = (chosen.note or "") + nest_note

    # Optional: early bound nudge from 15m wicks near rails
    if use_15m_assist and candles_15m and chosen.kind.is_dense and len(candles_15m) >= 8:
        recent = candles_15m[-16:]
        rh = max(float(c[2]) for c in recent)
        rl = min(float(c[3]) for c in recent)
        if rl < chosen.pred_low and chosen.pred_low - rl < 8:
            chosen.pred_low = round(rl, 1)
        if rh > chosen.pred_high and rh - chosen.pred_high < 8:
            chosen.pred_high = round(rh, 1)
        chosen.pred_mid = round((chosen.pred_low + chosen.pred_high) / 2, 1)
        chosen.note += "|15m_nudge"
    return chosen


def update_structure(
    state: StructureState,
    candles_1h: list[list[str]],
    *,
    candles_15m: Optional[list[list[str]]] = None,
    last: Optional[float] = None,
    break_confirm_bars: int = 1,
    gate: Optional[Any] = None,
    news_halt: bool = False,
    light: bool = False,
) -> StructureState:
    """Realtime track: expand/trim rails, confirm breaks, or rediscover.

    Never parks in empty transition once enough bars exist — rediscover/tip-lock
    always yields a dense box or channel. news_halt only flags halt (keeps structure).

    light=True (chart history walk): skip most full rediscovers; keep expand/break.
    """
    if len(candles_1h) < 20:
        if len(candles_1h) >= 8:
            tip = _tip_provisional(candles_1h, len(candles_1h) - 1, use_15m=state.use_15m_assist)
            tip.session = state.session
            tip.dxy_bias = state.dxy_bias
            return tip
        state.kind = StructureKind.TRANSITION
        state.note = "insufficient_bars"
        state.updated_at = time.time()
        return state

    i = len(candles_1h) - 1
    hi = float(candles_1h[i][2])
    lo = float(candles_1h[i][3])
    close = float(candles_1h[i][4])
    px = float(last) if last is not None else close

    # stamp session / news on state
    try:
        bar_ts = int(float(candles_1h[i][0])) / 1000.0
    except Exception:
        bar_ts = time.time()
    state.session = classify_session(bar_ts)
    if news_halt or (gate is not None and getattr(gate, "news_halt", False)):
        # keep living box/channel — halt trading only (no empty transition window)
        state.news_halt = True
        reason = f"news_halt:{getattr(gate, 'news_reason', '') or 'window'}"
        if reason not in (state.note or ""):
            state.note = (state.note or "") + f"|{reason}"
        if not state.kind.is_tradable:
            tip = _tip_provisional(candles_1h, i, use_15m=state.use_15m_assist)
            tip.news_halt = True
            tip.session = state.session
            tip.dxy_bias = state.dxy_bias
            tip.note = (tip.note or "") + f"|{reason}"
            tip.updated_at = time.time()
            return tip
        state.updated_at = time.time()
        # continue tracking rails below (do not return early)
    else:
        state.news_halt = False
    if gate is not None:
        state.dxy_bias = getattr(gate, "dxy_bias", "neutral") or "neutral"

    if state.kind in (StructureKind.TRANSITION, StructureKind.HALT) or state.broken:
        prev_broken = bool(state.broken)
        prev_id = state.structure_id
        nxt = discover(
            candles_1h,
            candles_15m=candles_15m,
            use_15m_assist=state.use_15m_assist,
        )
        # same id after break → force a fresh tip envelope (never post_break empty)
        if prev_broken and (not nxt.kind.is_tradable or nxt.structure_id == prev_id):
            nxt = _tip_provisional(candles_1h, i, use_15m=state.use_15m_assist)
            nxt.note = (nxt.note or "") + "|post_break_force"
        if prev_broken and nxt.kind.is_channel:
            nxt.await_retest = True
            nxt.note = (nxt.note or "") + "|await_retest"
        nxt.session = state.session
        nxt.dxy_bias = state.dxy_bias
        nxt.news_halt = state.news_halt
        return nxt

    # soft / tip provisional: promote formal scan when available; refresh tip after ~20 bars
    if "soft_dense" in (state.note or "") or "tip_lock" in (state.note or "") or "soft_channel" in (
        state.note or ""
    ):
        age = i - (state.detect_i if state.detect_i >= 0 else max(0, state.start_i))
        tip_every = 12 if light else 4
        if (age % tip_every == 0 or age >= 20) and (not light or age % tip_every == 0 or age >= 24):
            formal = discover(
                candles_1h,
                candles_15m=candles_15m,
                use_15m_assist=state.use_15m_assist,
                allow_soft=False,
            )
            if formal.kind.is_tradable and "soft_dense" not in (formal.note or "") and "tip_lock" not in (
                formal.note or ""
            ):
                formal.session = state.session
                formal.dxy_bias = state.dxy_bias
                formal.news_halt = state.news_halt
                return formal
            if age >= (24 if light else 20):
                # refresh tip lock — still always a box/channel
                nxt = discover(
                    candles_1h,
                    candles_15m=candles_15m,
                    use_15m_assist=state.use_15m_assist,
                    allow_soft=True,
                )
                nxt.session = state.session
                nxt.dxy_bias = state.dxy_bias
                nxt.news_halt = state.news_halt
                return nxt

    # Nested split + hot switch (peer kind/subkind anytime)
    hot_every = 8 if light else 2
    if state.kind.is_tradable and (i % hot_every == 0 or (not light and "nested" not in (state.note or ""))):
        cand = discover(
            candles_1h,
            candles_15m=candles_15m,
            use_15m_assist=state.use_15m_assist,
            allow_soft=False,
        )
        if (
            cand.kind.is_tradable
            and cand.structure_id
            and cand.structure_id != state.structure_id
            and _state_contains_state(state, cand)
        ):
            cand.session = state.session
            cand.dxy_bias = state.dxy_bias
            if "nested_prefer" not in (cand.note or ""):
                cand.note = (cand.note or "") + "|nested_prefer"
            cand.updated_at = time.time()
            return cand
        # Hot switch anytime across kinds; subkind (缓↔陡) every 4 bars + hysteresis
        stamp_subkind(state)
        if cand.kind.is_tradable and _should_hot_switch(state, cand):
            # don't abandon a fresh channel for dense within 8 bars of detect
            age = i - (state.detect_i if state.detect_i >= 0 else state.start_i)
            if (
                state.kind.is_channel
                and cand.kind.is_dense
                and age < 8
                and not _state_contains_state(state, cand)
            ):
                pass
            else:
                sub_only = cand.kind == state.kind
                if not sub_only or (i % 4 == 0):
                    cand.session = state.session
                    cand.dxy_bias = state.dxy_bias
                    if state.kind.is_channel and cand.kind == state.kind and state.await_retest:
                        cand.await_retest = True
                    if "hot_switch" not in (cand.note or ""):
                        cand.note = (
                            (cand.note or "")
                            + f"|hot_switch_from:{state.kind.value}:{state.subkind}"
                        )
                    cand.updated_at = time.time()
                    return cand

    # clear await_retest once price tags the entry rail zone
    if state.await_retest and state.kind.is_channel:
        width = max(state.width(), 1e-6)
        edge = 0.28
        if state.kind == StructureKind.CHANNEL_UP:
            zone_hi = state.pred_low + width * edge
            if lo <= zone_hi and px <= state.pred_mid:
                state.await_retest = False
                state.note = (state.note or "").replace("|await_retest", "") + "|retest_ok"
        elif state.kind == StructureKind.CHANNEL_DOWN:
            zone_lo = state.pred_high - width * edge
            if hi >= zone_lo and px >= state.pred_mid:
                state.await_retest = False
                state.note = (state.note or "").replace("|await_retest", "") + "|retest_ok"

    # refresh predicted bounds
    if state.kind.is_channel:
        # periodic re-fit so rails track new swings (was frozen one-shot → always miss)
        if i % 4 == 0:
            _refit_channel_rails(state, candles_1h, i)
        state.refresh_pred_at(i)
        # allow mild rail expand on swings near rails (use swing bar index, not i)
        swings = find_swings(candles_1h, left=2, right=2)
        fresh = [s for s in swings if s.i == i - 2]
        for s in fresh:
            lo_s, hi_s = state.bounds_at(s.i)
            if s.kind == "H" and abs(s.price - hi_s) <= 10:
                state.init_high = max(
                    state.init_high,
                    s.price - state.slope_high * (s.i - state.anchor_i),
                )
            if s.kind == "L" and abs(s.price - lo_s) <= 10:
                state.init_low = min(
                    state.init_low,
                    s.price - state.slope_low * (s.i - state.anchor_i),
                )
        state.refresh_pred_at(i)
        # hard-cap living slopes (refit/expand must not recreate flying wedges)
        state.slope_low = _clamp_channel_slope(float(state.slope_low))
        state.slope_high = _clamp_channel_slope(float(state.slope_high))
        state.refresh_pred_at(i)
        # curvature may cross mild↔steep → stamp so next hot_switch can fire
        prev_sk = state.subkind
        stamp_subkind(state)
        if prev_sk and state.subkind and prev_sk != state.subkind:
            state.structure_id = _sid(
                state.kind, state.start_i, detect_i=state.detect_i, subkind=state.subkind
            )
            state.note = (state.note or "") + f"|curve_shift:{prev_sk}->{state.subkind}"
        # steep rails that already left price → kill immediately (no multi-bar wait)
        if _runaway_outside(state, px=px):
            state.broken = True
            state.break_side = "up" if px > state.pred_high else "down"
            state.note = (state.note or "") + "|runaway_outside"
            nxt = discover(
                candles_1h,
                candles_15m=candles_15m,
                use_15m_assist=state.use_15m_assist,
            )
            if not nxt.kind.is_tradable or nxt.structure_id == state.structure_id:
                nxt = _tip_provisional(candles_1h, i, use_15m=state.use_15m_assist)
                nxt.note = (nxt.note or "") + "|after_runaway"
            nxt.session = state.session
            nxt.dxy_bias = state.dxy_bias
            nxt.news_halt = state.news_halt
            return nxt
    else:
        # dense: must wrap living K-lines — expand bounds, or end and rediscover
        max_w = float(MID_MAX) * 1.20
        wrap_hi = max(hi, close)
        wrap_lo = min(lo, close)
        new_hi = max(float(state.pred_high), wrap_hi)
        new_lo = min(float(state.pred_low), wrap_lo)
        new_w = new_hi - new_lo
        overflow = new_w > max_w
        # extreme single-bar jump far outside current box → always rediscover
        far = max(0.0, wrap_hi - state.pred_high, state.pred_low - wrap_lo)
        if overflow or far > 22.0:
            state.broken = True
            state.break_side = "up" if px >= state.pred_mid else "down"
            state.note = (state.note or "") + (
                f"|dense_overflow w={new_w:.1f}" if overflow else f"|dense_far={far:.1f}"
            )
            state.updated_at = time.time()
            nxt = discover(
                candles_1h,
                candles_15m=candles_15m,
                use_15m_assist=state.use_15m_assist,
            )
            if not nxt.kind.is_tradable or nxt.structure_id == state.structure_id:
                nxt = _tip_provisional(candles_1h, i, use_15m=state.use_15m_assist)
                nxt.note = (nxt.note or "") + "|after_dense_overflow"
            nxt.session = state.session
            nxt.dxy_bias = state.dxy_bias
            nxt.news_halt = state.news_halt
            return nxt
        if new_hi > state.pred_high + 1e-9 or new_lo < state.pred_low - 1e-9:
            state.pred_high = round(new_hi, 1)
            state.pred_low = round(new_lo, 1)
            state.note = (state.note or "") + "|dense_expand"
        # re-tier if width changed a lot
        w = state.pred_high - state.pred_low
        new_kind = classify_dense_tier(w)
        if new_kind != state.kind and state.kind.is_dense:
            state.kind = new_kind
            stamp_subkind(state)
            state.structure_id = _sid(
                new_kind, state.start_i, detect_i=state.detect_i, subkind=state.subkind
            )
            state.note = (state.note or "") + f"|tier_shift:{new_kind.value}"
        else:
            stamp_subkind(state)
        state.pred_mid = round((state.pred_low + state.pred_high) / 2, 1)
        state.end_i = i + 1
        # 窗体上下沿都要碰过；单边贴轨 → 改通道
        ok_e, why_e = _dense_both_edges_ok(
            candles_1h,
            max(0, state.start_i),
            i,
            float(state.pred_low),
            float(state.pred_high),
            min_each=2 if (i - max(0, state.start_i)) >= 8 else 1,
            touch_tol=0.14,
        )
        if not ok_e:
            for lb in (12, 16, 20, 24):
                ch = _soft_channel(
                    candles_1h,
                    i,
                    use_15m=state.use_15m_assist,
                    lookback=lb,
                    tip_mode=True,
                )
                if ch is not None and ch.kind.is_channel:
                    ch.session = state.session
                    ch.dxy_bias = state.dxy_bias
                    ch.news_halt = state.news_halt
                    ch.note = (ch.note or "") + f"|no_both_edges:{why_e}"
                    return ch
            nxt = _tip_provisional(candles_1h, i, use_15m=state.use_15m_assist)
            nxt.session = state.session
            nxt.dxy_bias = state.dxy_bias
            nxt.news_halt = state.news_halt
            nxt.note = (nxt.note or "") + f"|no_both_edges:{why_e}"
            return nxt
        # diagonal grind inside a horizontal box → promote to channel
        if (not light) or (i % 4 == 0):
            dir_ok, why_g = _window_is_directional_grind(
                candles_1h,
                max(0, state.start_i),
                i,
                width=float(state.width()),
            )
            if dir_ok:
                for lb in (12, 16, 20, 24):
                    ch = _soft_channel(
                        candles_1h,
                        i,
                        use_15m=state.use_15m_assist,
                        lookback=lb,
                        tip_mode=True,
                    )
                    if ch is not None and ch.kind.is_channel:
                        ch.session = state.session
                        ch.dxy_bias = state.dxy_bias
                        ch.news_halt = state.news_halt
                        ch.note = (ch.note or "") + f"|dense_to_channel:{why_g}"
                        return ch
        # still outside after expand (shouldn't happen) → runaway rediscover
        if _runaway_outside(state, px=px):
            state.broken = True
            state.break_side = "up" if px > state.pred_high else "down"
            state.note = (state.note or "") + "|dense_runaway"
            nxt = discover(
                candles_1h,
                candles_15m=candles_15m,
                use_15m_assist=state.use_15m_assist,
            )
            if not nxt.kind.is_tradable or nxt.structure_id == state.structure_id:
                nxt = _tip_provisional(candles_1h, i, use_15m=state.use_15m_assist)
                nxt.note = (nxt.note or "") + "|after_dense_runaway"
            nxt.session = state.session
            nxt.dxy_bias = state.dxy_bias
            nxt.news_halt = state.news_halt
            return nxt

    # break detection with session + optional 15m confirm
    side = _pierce_side(state, hi, lo, px)
    extra, aggressive = session_break_rules(state.session or classify_session(bar_ts))
    if gate is not None:
        extra = max(extra, int(getattr(gate, "break_confirm_extra", 0) or 0))
        if getattr(gate, "allow_aggressive_break", False):
            aggressive = True
    need_bars = max(0, int(break_confirm_bars) + int(extra))
    if aggressive:
        need_bars = max(0, need_bars - 1)

    if side:
        ok = True
        # Asia: always require 15m assist when available; otherwise stricter pierce
        if state.session == "asia":
            if candles_15m:
                ok = _assist_break_ok(
                    side,
                    candles_15m,
                    pred_low=state.pred_low,
                    pred_high=state.pred_high,
                )
            else:
                # no 15m: require close beyond rail (not just wick)
                pad = _break_buffer(state)
                if side == "up":
                    ok = close > state.pred_high + pad
                else:
                    ok = close < state.pred_low - pad
            state.assist_confirmed = ok
        elif state.use_15m_assist:
            ok = _assist_break_ok(
                side,
                candles_15m,
                pred_low=state.pred_low,
                pred_high=state.pred_high,
            )
            state.assist_confirmed = ok
        if ok:
            if state.pending_break_side == side and state.pending_break_i >= 0:
                if i - state.pending_break_i >= need_bars:
                    # confirmed — end structure (including with-trend break)
                    state.broken = True
                    state.break_side = side
                    state.note = f"break_{side}_confirmed|{state.session}"
                    state.updated_at = time.time()
                    # rediscover next — always a box/channel (never empty post_break)
                    nxt = discover(
                        candles_1h,
                        candles_15m=candles_15m,
                        use_15m_assist=state.use_15m_assist,
                    )
                    if not nxt.kind.is_tradable or nxt.structure_id == state.structure_id:
                        nxt = _tip_provisional(
                            candles_1h, i, use_15m=state.use_15m_assist
                        )
                        nxt.note = (nxt.note or "") + "|post_break_force"
                    if nxt.kind.is_channel:
                        nxt.await_retest = True
                        nxt.note = (nxt.note or "") + "|await_retest"
                    nxt.session = state.session
                    nxt.dxy_bias = state.dxy_bias
                    nxt.news_halt = state.news_halt
                    return nxt
            else:
                state.pending_break_side = side
                state.pending_break_i = i
        else:
            # pierce without confirm — hold
            state.pending_break_side = ""
            state.pending_break_i = -1
            state.note = f"pierce_{side}_unconfirmed_{state.session or 'sess'}"
    else:
        state.pending_break_side = ""
        state.pending_break_i = -1

    state.updated_at = time.time()
    return state


def coverage_stats(
    candles_1h: list[list[str]],
    *,
    step: int = 4,
    use_15m_assist: bool = False,
) -> dict[str, Any]:
    """Walk forward and measure how often a tradable kind is present."""
    if len(candles_1h) < 80:
        return {"n": 0, "tradable_pct": 0.0, "transition_pct": 1.0}
    n = 0
    tradable = 0
    transition = 0
    kinds: dict[str, int] = {}
    st = StructureState(kind=StructureKind.TRANSITION, use_15m_assist=use_15m_assist)
    for i in range(60, len(candles_1h), step):
        window = candles_1h[: i + 1]
        st = update_structure(st, window, break_confirm_bars=0)
        n += 1
        kinds[st.kind.value] = kinds.get(st.kind.value, 0) + 1
        if st.kind.is_tradable:
            tradable += 1
        if st.kind == StructureKind.TRANSITION:
            transition += 1
    return {
        "n": n,
        "tradable_pct": tradable / n if n else 0.0,
        "transition_pct": transition / n if n else 0.0,
        "kinds": kinds,
        "tight_max": TIGHT_MAX,
        "mid_max": MID_MAX,
    }
