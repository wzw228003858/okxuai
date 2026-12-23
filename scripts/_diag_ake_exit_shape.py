# -*- coding: utf-8 -*-
"""Long holds: can a tight early-flat catch AKE without cutting later trails?

AKE 2026-10-17: MFE +1.7% at minute 2, then close sat near -7% and SL at -10%.
Current shallow_mae needs peak<1%. h60 also needs peak<1% and dies after 60m.
Local 1m, h60 monthly tapes. No HTTP.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_ake_exit_shape.json"


def _idx(ts: list[int], t_ms: int) -> int:
    lo, hi = 0, len(ts)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts[mid] + 59_999 < t_ms:
            lo = mid + 1
        else:
            hi = mid
    return lo


def main() -> None:
    files = sorted((ROOT / "runs" / "bt_flows").glob("F_trades_A_bj01_sm_h60_*.json"))
    trades = []
    for f in files:
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side") or "").lower() == "long"]
    by_inst: dict[str, list] = {}
    for t in longs:
        by_inst.setdefault(str(t["inst"]), []).append(t)

    rows = []
    missing = 0
    for inst, legs in by_inst.items():
        raw = load_stored_candles(inst, "1m") or []
        bars = []
        for r in raw:
            try:
                bars.append((int(float(r[0])), float(r[2]), float(r[3]), float(r[4])))
            except Exception:
                continue
        bars.sort()
        ts = [b[0] for b in bars]
        for t in legs:
            entry = float(t["entry_px"])
            t0 = int(t["entry_ts"])
            t1 = int(t["exit_ts"])
            if entry <= 0:
                continue
            i0 = _idx(ts, t0)
            if i0 >= len(bars):
                missing += 1
                continue
            mfe = 0.0
            mae = 0.0
            # first time wick MAE crosses these, with mfe so far and close ret
            marks = {}
            # consecutive closes at or under -5% / -6% / -7%
            streak = {5: 0, 6: 0, 7: 0}
            streak_hit = {}
            seen = False
            for i in range(i0, len(bars)):
                bt, h, l, c = bars[i]
                if bt >= t1 and bt >= t0:
                    break
                if bt + 59_999 < t0:
                    continue
                seen = True
                hold_min = max(0, int((bt - t0) / 60_000))
                fav = (h - entry) / entry
                adv = (entry - l) / entry
                rc = (c - entry) / entry
                if fav > mfe:
                    mfe = fav
                if adv > mae:
                    mae = adv
                for thr in (0.06, 0.07, 0.08, 0.09):
                    key = f"mae{int(thr*100)}"
                    if key not in marks and mae >= thr:
                        marks[key] = {
                            "hold": hold_min,
                            "mfe": mfe,
                            "rc": rc,
                        }
                for pct, bit in ((5, -0.05), (6, -0.06), (7, -0.07)):
                    if rc <= bit:
                        streak[pct] += 1
                    else:
                        streak[pct] = 0
                    k20 = f"c{pct}_20_mfe3"
                    if k20 not in streak_hit and streak[pct] >= 20 and mfe < 0.03:
                        streak_hit[k20] = {"hold": hold_min, "mfe": mfe, "rc": rc}
                    k30 = f"c{pct}_30_mfe2"
                    if k30 not in streak_hit and streak[pct] >= 30 and mfe < 0.02:
                        streak_hit[k30] = {"hold": hold_min, "mfe": mfe, "rc": rc}
            if not seen:
                missing += 1
                continue
            px_ret = float(t.get("px_ret") or 0)
            pnl = float(t.get("pnl") or 0)
            rows.append(
                {
                    "inst": inst.split("-")[0],
                    "entry_bj": t.get("entry_bj"),
                    "reason": t.get("reason"),
                    "pnl": pnl,
                    "px_ret": px_ret,
                    "mfe": mfe,
                    "mae": mae,
                    "marks": marks,
                    "streak": streak_hit,
                }
            )

    def early_pnl(r, rc):
        pr = r["px_ret"]
        if abs(pr) < 1e-6:
            return None
        return r["pnl"] * (rc / pr)

    def cut(pred, rc_of):
        hit = []
        for r in rows:
            info = pred(r)
            if not info:
                continue
            ep = early_pnl(r, rc_of(info, r))
            hit.append((r, info, ep))
        def pack(xs):
            return {
                "n": len(xs),
                "pnl_if_held": round(sum(r["pnl"] for r, _, _ in xs), 1),
                "pnl_if_cut": round(sum(ep for _, _, ep in xs if ep is not None), 1),
            }
        win = [x for x in hit if x[0]["pnl"] > 0]
        lose = [x for x in hit if x[0]["pnl"] <= 0]
        by = {}
        for r, info, ep in hit:
            by.setdefault(r["reason"], []).append((r, info, ep))
        return {
            "n": len(hit),
            "win": pack(win),
            "lose": pack(lose),
            "by_reason": {k: pack(v) for k, v in sorted(by.items())},
            "examples": [
                {
                    "inst": r["inst"],
                    "entry_bj": r["entry_bj"],
                    "reason": r["reason"],
                    "pnl": round(r["pnl"], 1),
                    "mfe": round(r["mfe"] * 100, 2),
                    "hold": info.get("hold"),
                    "cut_rc": round(rc_of(info, r) * 100, 2),
                    "early": None if ep is None else round(ep, 1),
                }
                for r, info, ep in sorted(hit, key=lambda z: z[0]["pnl"])[:8]
            ],
            "best_held": [
                {
                    "inst": r["inst"],
                    "entry_bj": r["entry_bj"],
                    "reason": r["reason"],
                    "pnl": round(r["pnl"], 1),
                    "mfe": round(r["mfe"] * 100, 2),
                    "hold": info.get("hold"),
                }
                for r, info, ep in sorted(hit, key=lambda z: -z[0]["pnl"])[:5]
            ],
        }

    rules = {
        "mae8_while_mfe_lt2": cut(
            lambda r: r["marks"].get("mae8") if r["marks"].get("mae8", {}).get("mfe", 1) < 0.02 else None,
            lambda info, r: -0.08,
        ),
        "mae8_while_mfe_lt3": cut(
            lambda r: r["marks"].get("mae8") if r["marks"].get("mae8", {}).get("mfe", 1) < 0.03 else None,
            lambda info, r: -0.08,
        ),
        "mae7_while_mfe_lt2": cut(
            lambda r: r["marks"].get("mae7") if r["marks"].get("mae7", {}).get("mfe", 1) < 0.02 else None,
            lambda info, r: -0.07,
        ),
        "mae6_while_mfe_lt2": cut(
            lambda r: r["marks"].get("mae6") if r["marks"].get("mae6", {}).get("mfe", 1) < 0.02 else None,
            lambda info, r: -0.06,
        ),
        "close7_x30_mfe_lt2": cut(
            lambda r: r["streak"].get("c7_30_mfe2"),
            lambda info, r: info["rc"],
        ),
        "close6_x30_mfe_lt2": cut(
            lambda r: r["streak"].get("c6_30_mfe2"),
            lambda info, r: info["rc"],
        ),
        "close6_x20_mfe_lt3": cut(
            lambda r: r["streak"].get("c6_20_mfe3"),
            lambda info, r: info["rc"],
        ),
        "close5_x20_mfe_lt3": cut(
            lambda r: r["streak"].get("c5_20_mfe3"),
            lambda info, r: info["rc"],
        ),
    }
    # how many eventual SL never reached mfe 2% / 3%
    sl = [r for r in rows if r["reason"] == "sl"]
    payload = {
        "n_long": len(longs),
        "n_path": len(rows),
        "missing": missing,
        "sl_n": len(sl),
        "sl_mfe_lt2": sum(1 for r in sl if r["mfe"] < 0.02),
        "sl_mfe_lt3": sum(1 for r in sl if r["mfe"] < 0.03),
        "rules": rules,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("path", len(rows), "missing", missing, "sl", len(sl), "sl_mfe<2", payload["sl_mfe_lt2"], "sl_mfe<3", payload["sl_mfe_lt3"])
    for k, v in rules.items():
        print(k, "n", v["n"], "win", v["win"], "lose", v["lose"], "by", v["by_reason"])


if __name__ == "__main__":
    main()
