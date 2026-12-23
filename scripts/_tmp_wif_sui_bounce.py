# -*- coding: utf-8 -*-
"""SUI / VIRTUAL recovery timing vs mae depth — find bounce gate."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"


def entry_ms(t) -> int:
    et = float(t.get("entry_ts") or 0)
    if et < 1e12:
        et *= 1000
    return int(et) // 60_000 * 60_000


def walk(inst: str, px: float, em: int, hours: int = 20):
    by = {}
    for r in load_stored_candles(inst, "1m") or []:
        try:
            ts = int(float(r[0]))
            by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except Exception:
            continue
    peak = mae = 0.0
    trough_px = px
    reclaim_t = arm_t = None
    print(f"{inst} entry={px}")
    print(f"{'m':>4} {'peak%':>6} {'mae%':>6} {'rc%':>7} {'bounce%':>8} {'low':>10}")
    tt = em
    end = em + hours * 3600_000
    while tt <= end:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h, l, c = got[1], got[2], got[3]
            peak = max(peak, h / px - 1.0)
            if l < trough_px:
                trough_px = l
            mae = max(mae, (px - l) / px)
            rc = c / px - 1.0
            bounce = (c - trough_px) / px  # recovery from trough in entry units
            hm = (tt - em) // 60_000 + 1
            if reclaim_t is None and c >= px - 1e-15:
                reclaim_t = hm
            if arm_t is None and peak >= 0.03 - 1e-15:
                arm_t = hm
            # print milestones
            if hm in (4, 30, 53, 60, 90, 120, 166, 204, 240, 300, 360, 480, 600, 720) or (
                mae >= 0.05 - 1e-12 and abs(mae - 0.05) < 0.002 and hm % 10 == 0
            ):
                print(
                    f"{hm:4d} {peak*100:6.2f} {mae*100:6.2f} {rc*100:7.2f} "
                    f"{bounce*100:8.2f} {trough_px:10.6f}"
                )
        tt += 60_000
    print(f"  reclaim_m={reclaim_t} arm3_m={arm_t} final_peak={peak*100:.2f}")


def main() -> None:
    wif = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_wif_jan25.json").read_text(encoding="utf-8")
    )
    for want in ("SUI-USDT-SWAP", "VIRTUAL-USDT-SWAP", "WIF-USDT-SWAP", "ANIME-USDT-SWAP"):
        t = next(
            x
            for x in wif
            if x.get("inst") == want and str(x.get("reason")) == "wif_exit"
        )
        print("=" * 60)
        walk(want, float(t["entry_px"]), entry_ms(t))


if __name__ == "__main__":
    main()
