# -*- coding: utf-8 -*-
"""Re-run sk0 apr+may with keep_trades for per-trade audit."""
from __future__ import annotations

import csv
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_WORKERS"] = "2"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import _bt_probe_bj01_rank_vs_amp as probe  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

# probe module forces BT_KEEP_TRADES=0 — override after import
os.environ["BT_KEEP_TRADES"] = "1"

FLOW = probe.FLOW
TAG = "A_bj01_rva_sk0"
MONTHS = ["apr26", "may26"]
SK0 = {"skip_board_head": 0, "bj01_enter_head_skip": True, "bj01_entry_skip_abs_ret": 0.0}
REF = {"apr26": 26935.8, "may26": 91455.4}


def main() -> None:
    base = dict(ovn.BASE_A)
    ov = apply_spec_to_bt_kwargs(base, get_spec("off"))
    ov.update(probe.BASE_OV)
    ov.update(SK0)
    ov["keep_trades"] = True  # wins over env after kw.update(ov_clean)
    jobs = []
    for lab in MONTHS:
        for suf in ("daily.csv",):
            p = FLOW / f"F_overnight_{TAG}_{lab}_{suf}"
            # keep trades path separate
        (FLOW / f"F_overnight_{TAG}_{lab}_daily.csv").unlink(missing_ok=True)
        (FLOW / f"F_trades_{TAG}_{lab}.json").unlink(missing_ok=True)
        jobs.append((TAG, "A", lab, ov, "1m"))
    print(f"jobs={len(jobs)} keep_trades sk0 apr/may", flush=True)
    wins = [ovn._win(j[2]) for j in jobs]
    keep = min(ovn._ms(w[1]) for w in wins)
    last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    with ProcessPoolExecutor(
        max_workers=2, initializer=ovn._init, initargs=(keep, last)
    ) as ex:
        futs = [ex.submit(ovn._run_one, j) for j in jobs]
        for fut in futs:
            r = fut.result()
            print("DONE", r.get("key"), r.get("equity_end"), r.get("error"), flush=True)
    for lab in MONTHS:
        rows = list(
            csv.DictReader(
                (FLOW / f"F_overnight_{TAG}_{lab}_daily.csv").open(encoding="utf-8-sig")
            )
        )
        eq = float(rows[-1]["已实现权益"])
        print(f"{lab} end={eq:.1f} ref={REF[lab]} match={abs(eq-REF[lab])<1}", flush=True)
        tp = FLOW / f"F_trades_{TAG}_{lab}.json"
        print(f"trades {tp} n={len(json.loads(tp.read_text(encoding='utf-8')))}", flush=True)


if __name__ == "__main__":
    main()
