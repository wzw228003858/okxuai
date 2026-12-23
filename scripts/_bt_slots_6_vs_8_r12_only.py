#!/usr/bin/env python3
"""Random12 only for 6 vs 8 slots (fix degenerate 1-sample bug)."""
from __future__ import annotations

import gc
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

SEED = 20260818
YEAR = 365 * bt.DAY_MS
EQ0 = float(os.environ.get("BT_EQ0") or 3000)


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    t_min = stamps[0]
    cand = [t for t in stamps if t_min <= t <= last - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(12, len(cand_d))))
    print(f"cand={len(cand)} starts={len(starts)}", flush=True)
    keep = min(starts) - bt.DAY_MS
    maps = {
        inst: {t: r for t, r in m.items() if int(t) >= keep}
        for inst, m in maps.items()
        if any(int(t) >= keep for t in m)
    }
    stamps = [t for t in stamps if t >= keep]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep, http_workers=1)
    bt.GATES["min_abs_ret"] = 0.10
    for slots in (6, 8):
        samples = []
        for i, t0 in enumerate(starts, 1):
            r = a6.simulate_6slot(
                maps,
                stamps,
                set(),
                cool=False,
                eq0=EQ0,
                t0=t0,
                t1=t0 + YEAR,
                tp=0.03,
                sl=0.10,
                max_slots=slots,
                max_hold_h=18,
                sl_cool_h=1.0,
                entry_window_sec=0,
                intrabar=ib,
                topup_floor=0.0,
            )
            samples.append(r)
            print(
                f"{slots}slot r12 {i}/12 {r.get('range')} "
                f"pnl={r['pnl']:+.1f} dd={r['dd']:.1f}",
                flush=True,
            )
        pnls = sorted(s["pnl"] for s in samples)
        dds = sorted(s["dd"] for s in samples)
        print(
            f"{slots}slot r12 summary pos={sum(1 for p in pnls if p > 0)}/12 "
            f"med={pnls[len(pnls)//2]:+.1f} dd_med={dds[len(dds)//2]:.1f} "
            f"min={pnls[0]:+.1f} max={pnls[-1]:+.1f}",
            flush=True,
        )
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
