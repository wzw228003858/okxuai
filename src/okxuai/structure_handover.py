"""Structure / channel switch handover when regimes overlap."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .structure import StructureKind, StructureState


@dataclass
class HandoverDecision:
    mode: str = "none"  # none|exit|nested|replace
    cancel_prefixes: list[str] = field(default_factory=list)
    flatten: bool = False
    continue_place: bool = False  # after flatten, still place new structure orders
    reason: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "cancel_prefixes": list(self.cancel_prefixes),
            "flatten": self.flatten,
            "continue_place": self.continue_place,
            "reason": self.reason,
            "detail": self.detail,
        }


def _price_nested(inner: StructureState, outer: StructureState, *, pad: float = 2.0) -> bool:
    ow = outer.width()
    iw = inner.width()
    if ow <= 1e-9 or iw <= 1e-9 or iw >= ow * 0.90:
        return False
    return (
        inner.pred_low >= outer.pred_low - pad
        and inner.pred_high <= outer.pred_high + pad
    )


def _is_nested_switch(prev: StructureState, nxt: StructureState) -> bool:
    note = (nxt.note or "") + "|" + (prev.note or "")
    if "nested" in note:
        return True
    if prev.kind.is_tradable and nxt.kind.is_tradable:
        if _price_nested(nxt, prev) or _price_nested(prev, nxt):
            return True
    return False


def _pos_side(p: dict[str, Any]) -> str:
    """Return long|short|flat from OKX position row."""
    try:
        qty = float(p.get("pos") or 0)
    except Exception:
        qty = 0.0
    if qty == 0:
        return "flat"
    ps = str(p.get("posSide") or "")
    if ps in ("long", "short"):
        return ps
    return "long" if qty > 0 else "short"


def _one_side_compatible(
    nxt: StructureState,
    *,
    side: str,
    last: float,
    lo: float,
    hi: float,
    pad: float,
) -> tuple[bool, str]:
    """Whether a single long/short can ride into nxt (dual-rail aware)."""
    mid = nxt.pred_mid or (lo + hi) / 2.0
    edge = max(nxt.width() * 0.40, 3.0)

    # Channel books are dual-rail (下多上空 / 上空下多). Do NOT force
    # channel_up=long-only — that market-flattens fade shorts within seconds.
    if nxt.kind == StructureKind.CHANNEL_UP:
        if side == "long":
            return True, "keep_long_in_channel_up"
        if side == "short":
            return True, "keep_short_in_channel_up"
        return False, "channel_up_bad_side"
    if nxt.kind == StructureKind.CHANNEL_DOWN:
        if side == "short":
            return True, "keep_short_in_channel_down"
        if side == "long":
            return True, "keep_long_in_channel_down"
        return False, "channel_down_bad_side"

    # dense: long only below mid, short only above mid (edge books)
    if nxt.kind.is_dense:
        if side == "long" and last <= mid + pad:
            return True, "keep_long_dense"
        if side == "short" and last >= mid - pad:
            return True, "keep_short_dense"
        # both rails can be open on dense ladders — each side checked alone
        return False, "dense_side_mismatch"

    return False, "unknown_kind"


def position_compatible(
    nxt: StructureState,
    *,
    last: float,
    positions: list[dict[str, Any]],
) -> tuple[bool, str]:
    """
    Whether existing inventory can ride into the new structure.
    Incompatible → caller should flatten before arming new orders.

    Dual-rail / dense ladders may hold long+short together — each side is
    checked independently (do NOT reject on both_sides_open).
    """
    live = [p for p in positions if abs(float(p.get("pos") or 0)) > 1e-12]
    if not live:
        return True, "flat"
    if not nxt.kind.is_tradable:
        return False, "new_not_tradable"

    lo, hi = nxt.pred_low, nxt.pred_high
    if hi <= lo:
        return False, "bad_bounds"
    # must still be inside new envelope (small pad)
    pad = max(nxt.width() * 0.02, 0.5)
    if last < lo - pad or last > hi + pad:
        return False, "price_outside_new"

    sides = {_pos_side(p) for p in live} - {"flat"}
    if not sides:
        return True, "flat"

    reasons: list[str] = []
    for side in sorted(sides):
        ok, why = _one_side_compatible(
            nxt, side=side, last=last, lo=lo, hi=hi, pad=pad
        )
        if not ok:
            return False, why
        reasons.append(why)
    return True, "+".join(reasons)


def decide_handover(
    prev: StructureState,
    nxt: StructureState,
    *,
    last: float,
    positions: Optional[list[dict[str, Any]]] = None,
) -> HandoverDecision:
    """
    Refine overlap when structure_id / kind changes.

    - exit: leave market (transition / halt / broken)
    - nested: inner replaces outer — cancel outer orders; keep pos only if compatible
    - replace: peer box/channel swap or direction reverse — flatten + re-arm
    - none: same living structure (rails may still move — caller amends TP/SL)
    """
    positions = positions or []
    if not prev.structure_id and not prev.kind.is_tradable:
        return HandoverDecision(mode="none")

    # same book identity: keep inventory unless side no longer fits (e.g. dense mid cross)
    if prev.structure_id == nxt.structure_id and prev.kind == nxt.kind:
        if positions:
            ok, why = position_compatible(nxt, last=last, positions=positions)
            if not ok:
                pref = prev.kind.order_prefix if prev.kind.is_tradable else ""
                return HandoverDecision(
                    mode="replace",
                    cancel_prefixes=[pref] if pref else [],
                    flatten=True,
                    continue_place=True,
                    reason=f"inventory_mismatch:{why}",
                    detail={
                        "prev": prev.structure_id,
                        "nxt": nxt.structure_id,
                        "compat_reason": why,
                    },
                )
        return HandoverDecision(mode="none")

    prev_pref = prev.kind.order_prefix if prev.kind.is_tradable else ""
    cancel = [prev_pref] if prev_pref else []

    # leaving tradable → dead
    if prev.kind.is_tradable and (
        not nxt.kind.is_tradable or nxt.broken or nxt.kind in (StructureKind.TRANSITION, StructureKind.HALT)
    ):
        return HandoverDecision(
            mode="exit",
            cancel_prefixes=cancel
            or [
                StructureKind.DENSE_WIDE.order_prefix,
                StructureKind.DENSE_MID.order_prefix,
                StructureKind.DENSE_TIGHT.order_prefix,
                StructureKind.CHANNEL_UP.order_prefix,
                StructureKind.CHANNEL_DOWN.order_prefix,
            ],
            flatten=True,
            continue_place=False,
            reason="exit_to_transition",
            detail={"prev": prev.structure_id, "nxt": nxt.structure_id},
        )

    if not prev.kind.is_tradable:
        return HandoverDecision(mode="none")

    # channel direction flip — keep inventory if it still fits the new dual-rail book
    channel_pair = {StructureKind.CHANNEL_UP, StructureKind.CHANNEL_DOWN}
    if prev.kind in channel_pair and nxt.kind in channel_pair and prev.kind != nxt.kind:
        ok, why = position_compatible(nxt, last=last, positions=positions)
        return HandoverDecision(
            mode="replace",
            cancel_prefixes=cancel,
            flatten=bool(positions) and not ok,
            continue_place=True,
            reason="direction_reverse" if (not positions or not ok) else f"direction_reverse_keep:{why}",
            detail={
                "prev": prev.structure_id,
                "nxt": nxt.structure_id,
                "prev_kind": prev.kind.value,
                "nxt_kind": nxt.kind.value,
                "compat_reason": why,
            },
        )

    # same kind (tip soft structure_id churn) → keep inventory; only flatten if incompatible
    if prev.kind == nxt.kind and prev.kind.is_tradable:
        ok, why = position_compatible(nxt, last=last, positions=positions)
        if positions and not ok:
            return HandoverDecision(
                mode="replace",
                cancel_prefixes=cancel,
                flatten=True,
                continue_place=True,
                reason=f"same_kind_mismatch:{why}",
                detail={
                    "prev": prev.structure_id,
                    "nxt": nxt.structure_id,
                    "compat_reason": why,
                },
            )
        return HandoverDecision(
            mode="none",
            reason="same_kind_rails_refresh",
            detail={
                "prev": prev.structure_id,
                "nxt": nxt.structure_id,
                "compat_reason": why,
            },
        )

    # both tradable, different structure
    if _is_nested_switch(prev, nxt):
        ok, why = position_compatible(nxt, last=last, positions=positions)
        return HandoverDecision(
            mode="nested",
            cancel_prefixes=cancel,
            flatten=not ok,
            continue_place=True,
            reason=f"nested:{why}",
            detail={
                "prev": prev.structure_id,
                "nxt": nxt.structure_id,
                "compatible": ok,
                "compat_reason": why,
            },
        )

    # peer / kind replace — cancel old book; flatten only if inventory cannot ride
    ok, why = position_compatible(nxt, last=last, positions=positions)
    return HandoverDecision(
        mode="replace",
        cancel_prefixes=cancel,
        flatten=bool(positions) and not ok,
        continue_place=True,
        reason="peer_or_kind_replace" if (not positions or not ok) else f"peer_keep:{why}",
        detail={
            "prev": prev.structure_id,
            "nxt": nxt.structure_id,
            "prev_kind": prev.kind.value,
            "nxt_kind": nxt.kind.value,
            "compat_reason": why,
        },
    )


def clip_segment_time_overlaps(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Chart: when adjacent tradable segments overlap in time, clip the earlier
    segment's end to the later segment's start (handover seam).
    """
    if len(segments) <= 1:
        return list(segments)
    segs = [dict(s) for s in segments]
    segs.sort(key=lambda s: (int(s.get("time_start") or 0), int(s.get("time_end") or 0)))
    for i in range(len(segs)):
        a = segs[i]
        if not a.get("tradable", True):
            continue
        try:
            a0, a1 = int(a["time_start"]), int(a["time_end"])
        except Exception:
            continue
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if not b.get("tradable", True):
                continue
            try:
                b0, b1 = int(b["time_start"]), int(b["time_end"])
            except Exception:
                continue
            if b0 >= a1:
                break
            # time overlap → clip earlier (a) to later start
            if min(a1, b1) > max(a0, b0):
                # also require price overlap or different structure_id (regime switch)
                try:
                    alo, ahi = float(a["low"]), float(a["high"])
                    blo, bhi = float(b["low"]), float(b["high"])
                    price_ov = min(ahi, bhi) - max(alo, blo)
                except Exception:
                    price_ov = 1.0
                same_id = (a.get("structure_id") or "") == (b.get("structure_id") or "") and a.get(
                    "structure_id"
                )
                if price_ov > 0 or not same_id:
                    a1 = min(a1, b0)
                    a["time_end"] = a1
                    if "end_i" in a and "start_i" in b:
                        try:
                            a["end_i"] = min(int(a["end_i"]), int(b.get("start_i") or a["end_i"]))
                        except Exception:
                            pass
                    a["clipped_overlap"] = True
    # drop zero/negative duration
    out = []
    for s in segs:
        try:
            if int(s.get("time_end") or 0) > int(s.get("time_start") or 0):
                out.append(s)
        except Exception:
            out.append(s)
    return out
