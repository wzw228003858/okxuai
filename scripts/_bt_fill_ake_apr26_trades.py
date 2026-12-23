# -*- coding: utf-8 -*-
"""Fill the missing April 2026 sleeve+ake trade tape. One month, compound 500."""
from __future__ import annotations

import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _bt_probe_bj01_h60_sleeve06_ake_jan25_sep26 as ake  # noqa: E402
import _overnight_ac_opt_loop as ovn  # noqa: E402


def main() -> None:
    lab = "apr26"
    ov = ake._ov()
    _lab, start, end = ovn._win(lab)
    keep_ms = ovn._ms(start)
    last_ms = ovn._ms(end) - ovn.bt.HOUR_MS
    job = (ake.TAG, "A", lab, ov, "1m")
    print("jobs=1 workers=1 knife=ake apr26 keep_trades", flush=True)
    with ProcessPoolExecutor(
        max_workers=1, initializer=ovn._init, initargs=(keep_ms, last_ms)
    ) as ex:
        r = ex.submit(ovn._run_one, job).result()
    if r.get("error"):
        raise SystemExit(str(r["error"]))
    tp = ake.FLOW / f"F_trades_{ake.TAG}_{lab}.json"
    print(
        f"apr26 eq={r.get('equity_end')} ent={r.get('n_enter')} "
        f"sl={r.get('n_sl')} trail={r.get('n_trail')} trades={tp.exists()}",
        flush=True,
    )


if __name__ == "__main__":
    main()
