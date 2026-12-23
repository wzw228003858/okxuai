# -*- coding: utf-8 -*-
"""cap_exit v1 不过门：对照种子 vs trail 误杀 vs SL 救到，挖下一条形状条件。"""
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
from okxuai.history import fetch_history_candles, load_stored_candles, merge_by_ts, save_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
SCREEN = FLOW / "F_probe_bj01_cap_exit_screen_v1.json"
OUT = FLOW / "F_diag_cap_v1_omit.json"
MIN = 60_000
HOUR = 3_600_000


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _path(ib, inst: str, entry: float, entry_ts: int, exit_ts: int) -> dict:
    bars = []
    # prefer store+history for live seed; else IB
    if "CAP-USDT" in inst and entry_ts > 1_790_000_000_000:
        start = entry_ts - 10 * MIN
        end = exit_ts + 10 * MIN
        hist = fetch_history_candles(inst, "1m", after_ms=start, before_ms=end, max_pages=3)
        stored = load_stored_candles(inst, "1m") or []
        merged = merge_by_ts(stored, hist)
        save_stored_candles(inst, "1m", merged)
        for r in merged:
            t = int(float(r[0]))
            if t < start or t > end:
                continue
            bars.append((t, *map(float, r[1:5])))
    else:
        h0 = (entry_ts // HOUR) * HOUR
        h1 = (exit_ts // HOUR) * HOUR
        for href in range(h0, h1 + HOUR, HOUR):
            for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
                bars.append((int(float(r[0])), *map(float, r[1:5])))
    bars.sort()
    peak = mae = 0.0
    peak_m = None
    first_mae4 = None
    first_rc3 = None
    ease_after_dump = False  # rc > -2% after once rc<=-3 & mae>=4
    reclaim_after_dump = False  # rc > 0 after dump
    max_rc_after_dump = None
    dump_seen = False
    still_red_to_end = True
    milestones = []
    t0m = (entry_ts // MIN) * MIN
    for t, o, h, l, c in bars:
        if t + 59_999 < entry_ts:
            continue
        if t > exit_ts:
            break
        if min(h, l, c, entry) <= 0:
            continue
        fav = (h - entry) / entry
        adv = (entry - l) / entry
        rc = (c - entry) / entry
        hold = (t - t0m) // MIN + 1
        if fav > peak + 1e-15:
            peak = fav
            peak_m = hold
        mae = max(mae, adv)
        if mae >= 0.04 - 1e-15 and first_mae4 is None:
            first_mae4 = hold
        if rc <= -0.03 + 1e-15 and mae >= 0.04 - 1e-15 and first_rc3 is None:
            first_rc3 = hold
            dump_seen = True
        if dump_seen:
            if max_rc_after_dump is None or rc > max_rc_after_dump:
                max_rc_after_dump = rc
            if rc > -0.02 + 1e-15:
                ease_after_dump = True
            if rc > 0:
                reclaim_after_dump = True
        if hold in (15, 30, 35, 40, 45, 50, 55, 59) or hold == peak_m or hold == first_rc3:
            milestones.append(
                {
                    "hold": hold,
                    "bj": _bj(t)[11:16],
                    "peak_pct": round(peak * 100, 2),
                    "mae_pct": round(mae * 100, 2),
                    "rc_pct": round(rc * 100, 2),
                }
            )
    # peak stall: minutes from peak_m to first_rc3 with no new high (by def)
    stall_m = None
    if peak_m is not None and first_rc3 is not None:
        stall_m = int(first_rc3 - peak_m)
    return {
        "peak_pct": round(peak * 100, 3),
        "mae_pct": round(mae * 100, 3),
        "peak_m": peak_m,
        "first_mae4_m": first_mae4,
        "first_dump_m": first_rc3,
        "stall_peak_to_dump_m": stall_m,
        "ease_after_dump": ease_after_dump,
        "reclaim_after_dump": reclaim_after_dump,
        "max_rc_after_dump_pct": None
        if max_rc_after_dump is None
        else round(max_rc_after_dump * 100, 3),
        "milestones": milestones,
    }


def main() -> None:
    scr = json.loads(SCREEN.read_text(encoding="utf-8"))
    hits = scr["hits"]
    mis_trail = [h for h in hits if h["tag"] == "miskill" and h["base_reason"] == "trail"]
    saved_sl = [h for h in hits if h["tag"] == "saved" and h["base_reason"] == "sl"]
    # sample up to 8 each
    mis_s = sorted(mis_trail, key=lambda x: x["delta"])[:8]
    sav_s = sorted(saved_sl, key=lambda x: -x["delta"])[:6]
    ib = IntraBarResolver(offline=False, http_workers=2)
    ib.drop_cache_daily = False

    seed = {
        "lab": "live",
        "inst": "CAP-USDT-SWAP",
        "side": "long",
        "entry_bj": "2026-10-26 00:00:00",
        "entry_px": 0.1077053684210531,
        "entry_ts": 1792944000214,
        "exit_ts": 1792946884027,
        "tag": "seed",
        "base_reason": "sl",
        "delta": None,
    }
    rows = []
    for label, sample in (("seed", [seed]), ("miskill_trail_worst", mis_s), ("saved_sl_best", sav_s)):
        for h in sample:
            if label == "seed":
                inst, entry, ets, xts = h["inst"], h["entry_px"], h["entry_ts"], h["exit_ts"]
            else:
                # load from keep_trades
                lab = h["lab"]
                trades = json.loads(
                    (FLOW / f"F_trades_A_bj01_sm_slv06_fart_{lab}.json").read_text(encoding="utf-8")
                )
                tr = next(
                    (
                        t
                        for t in trades
                        if t.get("inst") == h["inst"]
                        and str(t.get("entry_bj")) == str(h.get("entry_bj"))
                    ),
                    None,
                )
                if not tr:
                    rows.append({"label": label, "hit": h, "error": "trade not found"})
                    continue
                inst = tr["inst"]
                entry = float(tr["entry_px"])
                ets = int(float(tr["entry_ts"]) * 1000) if float(tr["entry_ts"]) < 1e12 else int(tr["entry_ts"])
                xts = int(float(tr["exit_ts"]) * 1000) if float(tr["exit_ts"]) < 1e12 else int(tr["exit_ts"])
            path = _path(ib, inst, entry, ets, xts)
            rows.append(
                {
                    "label": label,
                    "lab": h.get("lab"),
                    "inst": str(h["inst"]).split("-")[0],
                    "tag": h.get("tag"),
                    "base_reason": h.get("base_reason"),
                    "delta": h.get("delta"),
                    "fire_hold": h.get("hold_m_fire"),
                    "fire_peak": h.get("peak_pct"),
                    "path": path,
                }
            )
            print(
                f"{label} {h.get('lab')} {str(h['inst']).split('-')[0]} "
                f"peak={path['peak_pct']}% @{path['peak_m']}m "
                f"dump@{path['first_dump_m']} stall={path['stall_peak_to_dump_m']} "
                f"ease={path['ease_after_dump']} reclaim={path['reclaim_after_dump']} "
                f"max_rc_after={path['max_rc_after_dump_pct']}",
                flush=True,
            )

    # feature contrast
    def agg(name: str, pred):
        xs = [r for r in rows if r.get("label") == name and "path" in r]
        return {
            "n": len(xs),
            "peak_p50": sorted(r["path"]["peak_pct"] for r in xs)[len(xs) // 2] if xs else None,
            "stall_p50": sorted(
                (r["path"]["stall_peak_to_dump_m"] or -1) for r in xs
            )[len(xs) // 2]
            if xs
            else None,
            "ease_frac": sum(1 for r in xs if r["path"]["ease_after_dump"]) / len(xs) if xs else None,
            "reclaim_frac": sum(1 for r in xs if r["path"]["reclaim_after_dump"]) / len(xs)
            if xs
            else None,
            "max_rc_after_p50": sorted(
                (r["path"]["max_rc_after_dump_pct"] or 99) for r in xs
            )[len(xs) // 2]
            if xs
            else None,
        }

    out = {
        "note": "cap v1 omit: seed vs worst trail miskills vs best SL saves",
        "v1_gate": {"n_fire": scr["n_fire"], "miskill_rate": scr["miskill_rate"], "sum_delta": scr["sum_delta"]},
        "agg": {
            "seed": agg("seed", None),
            "miskill_trail": agg("miskill_trail_worst", None),
            "saved_sl": agg("saved_sl_best", None),
        },
        "rows": rows,
        "v2_draft": [
            "peak ∈ [2%, 3%) — seed 2.5%; many trail mis peak 1.0–1.9%",
            "stall: peak_m → dump ≥8m (seed ~8–10m from peak@30 to dump@38)",
            "after dump: max_rc ≤ −2% until fire (no ease above −2%) — check seed",
            "or fire tighter: mae≥5% & rc≤−5% with peak[2%,3)",
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    print("agg", json.dumps(out["agg"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
