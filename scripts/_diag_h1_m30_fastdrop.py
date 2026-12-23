# -*- coding: utf-8 -*-
"""Hour-1 longs with prior-30m >= 12%: path in the first 30 minutes.

Compare to AKE 2026-10-17, which closed -1.9% in minute 1 and -5.8% by minute 15.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

TARGETS = {
    ("ACT", "2025-12-21 01:00:00"),
    ("JELLYJELLY", "2025-12-15 01:00:00"),
    ("BSB", "2026-05-17 01:00:00"),
    ("COAI", "2025-11-16 01:00:00"),
}


def bj_hour(t_ms: int) -> int:
    return ((t_ms // 1000) + 8 * 3600) // 3600 % 24


def main() -> None:
    files = sorted((ROOT / "runs" / "bt_flows").glob("F_trades_A_bj01_sm_h60_*.json"))
    hits = []
    for f in files:
        for t in json.loads(f.read_text(encoding="utf-8")):
            inst = str(t.get("inst") or "").split("-")[0]
            if (inst, t.get("entry_bj")) in TARGETS and str(t.get("side")).lower() == "long":
                hits.append(t)
    print("found", len(hits))
    for t in hits:
        inst = str(t["inst"])
        entry = float(t["entry_px"])
        t0 = int(t["entry_ts"])
        t1 = int(t["exit_ts"])
        raw = load_stored_candles(inst, "1m") or []
        bars = []
        for r in raw:
            try:
                bars.append((int(float(r[0])), float(r[1]), float(r[2]), float(r[3]), float(r[4])))
            except Exception:
                continue
        bars.sort()
        mfe = mae = 0.0
        worst_close = 0.0
        first_green = None
        checkpoints = {}
        print(
            f"\n{inst.split('-')[0]} {t.get('entry_bj')} entry {entry} "
            f"reason {t.get('reason')} pnl {float(t.get('pnl') or 0):.1f} "
            f"hold_h {t.get('hold_h')} px_ret {float(t.get('px_ret') or 0)*100:.2f}%"
        )
        for bt, o, h, l, c in bars:
            if bt + 59_999 < t0:
                continue
            if bt >= t1 and bt >= t0:
                break
            hold = int((bt - t0) / 60_000)
            if hold > 40:
                break
            fav = (h - entry) / entry
            adv = (entry - l) / entry
            rc = (c - entry) / entry
            mfe = max(mfe, fav)
            mae = max(mae, adv)
            worst_close = min(worst_close, rc)
            if first_green is None and rc > 0.001:
                first_green = hold
            if hold in (1, 3, 5, 10, 15, 20, 30):
                checkpoints[hold] = (round(rc * 100, 2), round(mfe * 100, 2), round(mae * 100, 2))
        print("  min: close% / mfe% / mae%", checkpoints)
        print(
            f"  30m mfe {mfe*100:.2f}% mae {mae*100:.2f}% worst_close {worst_close*100:.2f}% "
            f"first_green_min {first_green}"
        )


if __name__ == "__main__":
    main()
