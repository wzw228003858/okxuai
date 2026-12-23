# -*- coding: utf-8 -*-
"""plat4 fullwin 亏月 vs 救到：拆 1m 路径形状（禁瞎拧 thr）。"""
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

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_dood"
MIN, HOUR = 60_000, 3_600_000
BJ = timezone(timedelta(hours=8))

# fullwin fires + seed CAP
LEGS = [
    ("jan25", "MORPHO-USDT-SWAP", "2025-01-06 01:00:00", "lose"),
    ("apr25", "LPT-USDT-SWAP", "2025-04-10 01:00:00", "lose"),
    ("apr25", "AVAX-USDT-SWAP", "2025-04-13 00:00:00", "lose"),
    ("jun25", "MOVE-USDT-SWAP", "2025-06-25 00:00:00", "save"),
    ("jul25", "OP-USDT-SWAP", "2025-07-23 00:00:00", "save"),
    ("nov25", "UNI-USDT-SWAP", "2025-11-19 00:00:00", "save"),
    ("dec25", "XPL-USDT-SWAP", "2025-12-10 00:00:00", "lose"),
    ("feb26", "XRP-USDT-SWAP", "2026-02-10 00:00:00", "save"),
    ("jul26", "ZEC-USDT-SWAP", "2026-07-13 01:00:00", "save"),
    ("aug26", "ADA-USDT-SWAP", "2026-08-07 00:00:00", "save"),
]


def ts_ms(tr, k):
    v = float(tr[k])
    return int(v * 1000) if v < 1e12 else int(v)


def load_bars(ib, inst, t0, t1):
    out = []
    for href in range((t0 // HOUR) * HOUR, (t1 // HOUR) * HOUR + HOUR, HOUR):
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                out.append((int(float(r[0])), *map(float, r[1:5])))
            except Exception:
                pass
    out.sort()
    return out


def walk(bars, entry, ets, xts):
    peak = mae = 0.0
    peak_m = None
    plat4 = False
    t0m = (ets // MIN) * MIN
    marks = {}
    fire = None
    # after fire: did path go to SL-like?
    post = {}
    for t, _o, h, l, c in bars:
        if t + 59_999 < ets:
            continue
        if t > xts:
            break
        if h <= 0 or l <= 0 or c <= 0 or entry <= 0:
            continue
        fav = (h - entry) / entry
        adv = (entry - l) / entry
        rc = (c - entry) / entry
        hold = (t - t0m) // MIN + 1
        if fav > peak:
            peak = fav
            peak_m = hold
        if adv > mae:
            mae = adv
        if peak >= 0.02 - 1e-15:
            break
        if hold == 360:
            marks["at360"] = dict(hold=hold, rc=rc, mae=mae, peak=peak)
        # plat4: hold>=360 mae still <4%
        if hold >= 360 and mae < 0.04 - 1e-15:
            plat4 = True
            if "plat4" not in marks:
                marks["plat4"] = dict(hold=hold, rc=rc, mae=mae, peak=peak)
        for name, thr in (("mae3", 0.03), ("mae4", 0.04), ("mae5", 0.05), ("mae6", 0.06), ("mae8", 0.08)):
            if name not in marks and mae >= thr - 1e-15:
                marks[name] = dict(hold=hold, rc=rc, mae=mae, peak=peak)
        if "rc3" not in marks and rc <= -0.03 + 1e-15:
            marks["rc3"] = dict(hold=hold, rc=rc, mae=mae, peak=peak)
        if "rc5" not in marks and rc <= -0.05 + 1e-15:
            marks["rc5"] = dict(hold=hold, rc=rc, mae=mae, peak=peak)
        # plat4 fire
        if fire is None and plat4 and peak >= 0.01 - 1e-15 and peak_m is not None and peak_m <= 60:
            if hold >= 360 and mae >= 0.04 - 1e-15 and rc <= -0.03 + 1e-15:
                fire = dict(hold=hold, rc=rc, mae=mae, peak=peak)
        if fire is not None:
            if "post_mae6" not in post and mae >= 0.06 - 1e-15:
                post["post_mae6"] = hold
            if "post_mae8" not in post and mae >= 0.08 - 1e-15:
                post["post_mae8"] = hold
            if "post_mae10" not in post and mae >= 0.10 - 1e-15:
                post["post_mae10"] = hold
            if "post_rc5" not in post and rc <= -0.05 + 1e-15:
                post["post_rc5"] = hold
            # reclaim after fire?
            if "reclaim_p5" not in post and rc >= -0.005:
                post["reclaim_p5"] = hold
            if "reclaim0" not in post and rc >= 0:
                post["reclaim0"] = hold
    # ease: after first mae>=3%, did close ever get back above -2%?
    ease = False
    saw3 = False
    for t, _o, h, l, c in bars:
        if t + 59_999 < ets or t > xts:
            continue
        if entry <= 0:
            continue
        adv = (entry - l) / entry
        rc = (c - entry) / entry
        if adv >= 0.03 - 1e-15:
            saw3 = True
        if saw3 and rc > -0.02 + 1e-15:
            ease = True
            break
    return marks, fire, post, peak, peak_m, mae, ease


def main():
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    rows = []
    for lab, inst, ebj, tag in LEGS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        tr = next(
            t
            for t in trades
            if t.get("inst") == inst and t.get("entry_bj") == ebj and t.get("side") == "long"
        )
        ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
        bars = load_bars(ib, inst, ets, xts)
        marks, fire, post, peak, peak_m, mae, ease = walk(
            bars, float(tr["entry_px"]), ets, xts
        )
        at360 = marks.get("at360") or {}
        row = {
            "tag": tag,
            "lab": lab,
            "inst": inst.split("-")[0],
            "base": tr["reason"],
            "base_pnl": round(float(tr["pnl"]), 1),
            "base_px": round(float(tr.get("px_ret") or 0) * 100, 2),
            "peak_pct": round(peak * 100, 2),
            "peak_m": peak_m,
            "final_mae": round(mae * 100, 2),
            "mae360": round(float(at360.get("mae") or 0) * 100, 2) if at360 else None,
            "rc360": round(float(at360.get("rc") or 0) * 100, 2) if at360 else None,
            "fire": fire,
            "post": post,
            "ease_after_mae3": ease,
            "hold_tot": (xts - ets) // MIN + 1,
        }
        rows.append(row)
        f = fire or {}
        print(
            f"{tag:4} {lab} {row['inst']:6} base={row['base']:16} pnl={row['base_pnl']:+7.1f} "
            f"px={row['base_px']:+6.2f}% peak={row['peak_pct']:.2f}%@{peak_m} "
            f"mae360={row['mae360']} rc360={row['rc360']} "
            f"fire={f.get('hold')} rc={None if not f else round(f['rc']*100,2)} "
            f"mae={None if not f else round(f['mae']*100,2)} "
            f"post={post} ease={ease}"
        )
    out = FLOW / "F_diag_plat_fullwin_path_shape.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("OUT", out)


if __name__ == "__main__":
    main()
