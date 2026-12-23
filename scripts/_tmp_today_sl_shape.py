# -*- coding: utf-8 -*-
"""Today's closed SWAP legs from OKX MCP dump + 1m shape vs special-exit rules."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

BJ = timezone(timedelta(hours=8))
TODAY = "2026-10-26"
DUMP = Path(
    r"C:\Users\Administrator\.cursor\projects\d-okxuai\agent-tools"
    r"\f0e31894-3e5a-43ca-8729-f01f9ff63a2f.txt"
)
OUT = ROOT / "runs" / "bt_flows" / f"F_diag_live_sl_shape_{TODAY.replace('-', '')}.json"


def _bj(ms: int | float) -> datetime:
    return datetime.fromtimestamp(float(ms) / 1000.0, BJ)


def load_today() -> list[dict]:
    raw = json.loads(DUMP.read_text(encoding="utf-8"))
    rows = raw["data"]["data"]
    out = []
    for r in rows:
        ut = int(r["uTime"])
        ct = int(r["cTime"])
        ubj = _bj(ut)
        cbj = _bj(ct)
        if ubj.strftime("%Y-%m-%d") != TODAY and cbj.strftime("%Y-%m-%d") != TODAY:
            continue
        open_px = float(r["openAvgPx"])
        close_px = float(r["closeAvgPx"])
        side = str(r.get("direction") or r.get("posSide") or "")
        if side == "short":
            px_ret = (open_px - close_px) / open_px
        else:
            px_ret = (close_px - open_px) / open_px
        out.append(
            {
                "inst": r["instId"],
                "side": side,
                "open_px": open_px,
                "close_px": close_px,
                "pnl": float(r["pnl"]),
                "realizedPnl": float(r["realizedPnl"]),
                "pnlRatio": float(r["pnlRatio"]),
                "px_ret": px_ret,
                "open_bj": cbj.strftime("%Y-%m-%d %H:%M:%S"),
                "close_bj": ubj.strftime("%Y-%m-%d %H:%M:%S"),
                "open_ts": ct,
                "close_ts": ut,
                "type": r.get("type"),
                "lever": r.get("lever"),
                "posId": r.get("posId"),
            }
        )
    out.sort(key=lambda x: x["close_ts"])
    return out


def shape_one(tr: dict) -> dict:
    from okxuai.history import ensure_candles

    inst = tr["inst"]
    entry = float(tr["open_px"])
    side = tr["side"]
    is_long = side == "long"
    entry_ts = int(tr["open_ts"])
    exit_ts = int(tr["close_ts"])
    # pull 1m covering hold (+ a bit before for vh pre-window)
    need_from = entry_ts - 90 * 60_000
    rows = ensure_candles(inst, "1m", limit=3000, refresh_tip=True) or []
    bars = []
    for r in rows:
        t = int(float(r[0]))
        if t < need_from or t > exit_ts + 60_000:
            continue
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        if min(o, h, l, c) <= 0:
            continue
        bars.append((t, o, h, l, c))
    bars.sort()

    peak = mae = 0.0
    h60_mae = 0.0
    path = []
    soft_ts = None
    soft_90120 = False
    deep_m = 0
    seen_mae3 = False
    first_mae1_m = None
    first_mae2_m = None
    first_mae3_m = None
    first_mae5_m = None
    first_mae8_m = None
    ease_after_mae2 = False
    ease_after_mae3 = False
    reclaim = False
    m15_close = None
    for t, o, h, l, c in bars:
        if t + 59_999 < entry_ts:
            continue
        if t > exit_ts:
            break
        if is_long:
            fav = (h - entry) / entry
            adv = (entry - l) / entry
            rc = (c - entry) / entry
        else:
            fav = (entry - l) / entry
            adv = (h - entry) / entry
            rc = (entry - c) / entry
        hold_m = (t - (entry_ts // 60_000) * 60_000) // 60_000 + 1
        peak = max(peak, fav)
        mae = max(mae, adv)
        if hold_m <= 60:
            h60_mae = max(h60_mae, adv)
        if mae >= 0.01 - 1e-15 and first_mae1_m is None:
            first_mae1_m = hold_m
        if mae >= 0.02 - 1e-15 and first_mae2_m is None:
            first_mae2_m = hold_m
        if mae >= 0.03 - 1e-15 and first_mae3_m is None:
            first_mae3_m = hold_m
            seen_mae3 = True
        if mae >= 0.05 - 1e-15 and first_mae5_m is None:
            first_mae5_m = hold_m
        if mae >= 0.08 - 1e-15 and first_mae8_m is None:
            first_mae8_m = hold_m
        if first_mae2_m is not None and rc > -0.01 + 1e-15:
            ease_after_mae2 = True
        if first_mae3_m is not None and rc > -0.015 + 1e-15:
            ease_after_mae3 = True
        if fav >= 0 and hold_m > 1:
            reclaim = True
        if hold_m == 15:
            m15_close = rc
        if seen_mae3 and rc <= -0.03 + 1e-15:
            deep_m += 1
        if (
            seen_mae3
            and soft_ts is None
            and hold_m >= 30
            and rc > -0.02 + 1e-15
        ):
            soft_ts = t
        if seen_mae3 and 90 <= hold_m <= 120 and rc > -0.02 + 1e-15:
            soft_90120 = True
        path.append(
            {
                "hold_m": hold_m,
                "bj": _bj(t).strftime("%H:%M"),
                "rc": round(rc, 5),
                "peak": round(peak, 5),
                "mae": round(mae, 5),
            }
        )

    hold_min = max((exit_ts - entry_ts) // 60_000, 1)
    # special-exit rule checks (causal shape match, not whether live fired)
    checks = {}
    # sm08L long only: peak<1% mae>=8% still red
    checks["sm08L"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and peak < 0.01 - 1e-15
            and mae >= 0.08 - 1e-15
            and (path[-1]["rc"] < 0 if path else False)
        ),
        "note": "peak<1% + MAE≥8% 仍红",
    }
    # fart long
    checks["fart"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and peak >= 0.005 - 1e-15
            and peak < 0.01 - 1e-15
            and h60_mae >= 0.02 - 1e-15
            and ease_after_mae2
            and first_mae3_m is not None
            and not ease_after_mae3  # after mae3 never ease >-1.5% — if ease happened, dead
            and hold_min >= 60
            and mae >= 0.05 - 1e-15
            and (path[-1]["rc"] <= -0.05 + 1e-15 if path else False)
        ),
        "note": "峰[0.5%,1)+h1mae≥2+缓mae2+禁缓mae3+hold≥60 mae≥5 rc≤-5",
        "detail": {
            "peak": round(peak, 5),
            "h60_mae": round(h60_mae, 5),
            "ease_mae2": ease_after_mae2,
            "ease_mae3_dead": ease_after_mae3,
            "first_mae5_m": first_mae5_m,
        },
    }
    # bera short v5
    checks["bera"] = {
        "eligible": not is_long,
        "match": bool(
            (not is_long)
            and h60_mae >= 0.03 - 1e-15
            and peak < 0.004 - 1e-15
            and soft_ts is not None
            and soft_90120
            and deep_m <= 25
            and hold_min >= 120
            and mae >= 0.03 - 1e-15
            and mae < 0.045 - 1e-15
            and (path[-1]["rc"] <= -0.02 + 1e-15 if path else False)
        ),
        "note": "空 峰<0.4% soft90-120 deep≤25 hold≥120 mae[3,4.5) rc≤-2",
        "detail": {
            "peak": round(peak, 5),
            "h60_mae": round(h60_mae, 5),
            "soft": soft_ts is not None,
            "soft_90120": soft_90120,
            "deep_m": deep_m,
            "mae": round(mae, 5),
        },
    }
    # aave soft8 long
    checks["aave"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and first_mae1_m is not None
            and first_mae1_m >= 8  # first touch 1% hold>=8 within 2h — approx peak soft
            and hold_min >= 240
            and peak < 0.03 - 1e-15
            and (path[-1]["rc"] <= -0.05 + 1e-15 if path else False)
            and not reclaim
        ),
        "note": "多 soft8+hold≥4h peak<3% rc≤-5 未收复（近似）",
        "detail": {"first_mae1_m": first_mae1_m, "peak": round(peak, 5), "reclaim": reclaim},
    }
    # wif long
    checks["wif"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and h60_mae >= 0.03 - 1e-15
            and first_mae3_m is not None
            and hold_min >= (first_mae3_m or 0) + 600
            and peak < 0.005 - 1e-15
            and mae >= 0.06 - 1e-15
            and (path[-1]["rc"] < 0 if path else False)
            and not reclaim
        ),
        "note": "多 首小时MAE≥3 +磨≥600 +峰<0.5% +MAE≥6 未收复",
    }
    # pnut long
    checks["pnut"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and first_mae1_m is not None
            and first_mae1_m <= 15
            and peak < 0.03 - 1e-15
            and first_mae5_m is not None
            and first_mae5_m >= 600
            and (path[-1]["rc"] < 0 if path else False)
        ),
        "note": "多 首触1%≤15m peak<3% 首触5%≥600m 仍红",
        "detail": {"first_mae1_m": first_mae1_m, "first_mae5_m": first_mae5_m, "peak": round(peak, 5)},
    }
    # h60 / ct_shape: hold 40-60, peak>=0.2%<1%, mae>=3%, still red — simplified
    checks["h60"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and 40 <= hold_min < 60
            and peak >= 0.002 - 1e-15
            and peak < 0.01 - 1e-15
            and mae >= 0.03 - 1e-15
            and (path[-1]["rc"] <= -0.03 + 1e-15 if path else False)
        ),
        "note": "多 hold∈[40,60) peak[0.2%,1) mae≥3 rc≤-3（其它条未全检）",
    }
    # shallow stuck / fade3 / vh / park4 / act10 — rough flags only
    checks["fade3_like"] = {
        "eligible": is_long,
        "match": bool(
            is_long
            and m15_close is not None
            and m15_close < 0
            and 0.01 <= peak < 0.03
            and hold_min >= 60
        ),
        "note": "近似：15m收阴 + 峰1–3%（fade3 全条未全检）",
    }

    likely_sl = abs(tr["pnlRatio"]) >= 0.45 or abs(tr["px_ret"]) >= 0.09
    return {
        **tr,
        "likely_sl10": likely_sl,
        "hold_min": hold_min,
        "peak": round(peak, 5),
        "mae": round(mae, 5),
        "h60_mae": round(h60_mae, 5),
        "m15_rc": None if m15_close is None else round(m15_close, 5),
        "n_1m": len(path),
        "path_tail": path[-8:] if path else [],
        "path_head": path[:8] if path else [],
        "checks": checks,
        "matched_rules": [k for k, v in checks.items() if v.get("match")],
        "near_miss": {
            k: v
            for k, v in checks.items()
            if v.get("eligible") and not v.get("match")
        },
    }


def main() -> None:
    legs = load_today()
    print(f"today closes n={len(legs)}", flush=True)
    shaped = []
    for tr in legs:
        print(
            f"  {tr['close_bj']} {tr['side']:5} {tr['inst']:22} "
            f"pnl={tr['pnl']:+8.1f} ratio={tr['pnlRatio']*100:+6.1f}% "
            f"px={tr['px_ret']*100:+6.2f}% open={tr['open_bj']}",
            flush=True,
        )
    # focus SL-like and all for shape
    for tr in legs:
        if tr["pnl"] >= 0 and abs(tr["pnlRatio"]) < 0.4:
            # still shape winners lightly? skip winners unless user wants all
            continue
        print(f"\nSHAPE {tr['inst']} {tr['side']} …", flush=True)
        s = shape_one(tr)
        shaped.append(s)
        print(
            f"  hold={s['hold_min']}m peak={s['peak']*100:.2f}% mae={s['mae']*100:.2f}% "
            f"h60={s['h60_mae']*100:.2f}% likely_sl={s['likely_sl10']} "
            f"matched={s['matched_rules']}",
            flush=True,
        )
        for k, v in s["checks"].items():
            if not v.get("eligible"):
                continue
            mark = "HIT" if v.get("match") else "miss"
            print(f"    {mark:4} {k}: {v.get('note')}", flush=True)
            if v.get("detail"):
                print(f"         {v['detail']}", flush=True)

    # also shape any remaining losers not caught
    losers = [t for t in legs if t["pnl"] < 0]
    for tr in losers:
        if any(s["posId"] == tr["posId"] for s in shaped):
            continue
        s = shape_one(tr)
        shaped.append(s)

    summary = {
        "day": TODAY,
        "source": "OKX positions-history MCP (one key — may be one D account)",
        "n_closes": len(legs),
        "n_losers": sum(1 for t in legs if t["pnl"] < 0),
        "closes": legs,
        "shaped_losers": shaped,
        "special_exit_stack_live": [
            "sm08L(long)",
            "h60",
            "vh",
            "park4",
            "fade3",
            "act10",
            "wif",
            "aave",
            "pnut",
            "fart",
            "bera(short)",
            "aixbt(short)",
            "div/carry",
        ],
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nOUT {OUT}", flush=True)


if __name__ == "__main__":
    main()
