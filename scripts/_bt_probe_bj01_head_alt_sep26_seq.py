# -*- coding: utf-8 -*-
"""Sep26 only: head-alt knives, 1m hold, sequential (no process pool). Probe only."""
from __future__ import annotations

import csv
import json
import os
import sys
import time
import traceback
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_head_alt_jan_sep26 import KNIVES  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_probe_bj01_head_alt_sep26_seq.json"


def _last_eq(tag: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    keep, last = ovn._ms(ovn._win(LAB)[1]), ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    results: dict[str, dict] = {}
    print(
        f"seq sep26 knives={[k[0] for k in KNIVES]} hold=1m workers=1",
        flush=True,
    )
    t0 = time.perf_counter()
    for name, tag, kov in KNIVES:
        ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
        ov.update(CORE)
        ov.update(
            {
                "peak_stall_min": 0.0,
                "peak_stall_cap": 0.0,
                "bj01_skip_h1_after_h0_long_div": False,
                "keep_trades": True,
                "stop_at_min_eq": False,
            }
        )
        ov.update(kov)
        for suffix in ("daily.csv",):
            p = FLOW / f"F_overnight_{tag}_{LAB}_{suffix}"
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        tp = FLOW / f"F_trades_{tag}_{LAB}.json"
        try:
            tp.unlink(missing_ok=True)
        except Exception:
            pass
        print(f"\n=== START {name} ({tag}) {kov} ===", flush=True)
        try:
            r = ovn._run_one((tag, "A", LAB, ov, "1m"))
            eq, dd, end = _last_eq(tag)
            row = {
                "eq": round(eq, 1),
                "dd": round(dd, 2),
                "end": end,
                "n_skip_thin": int((r or {}).get("n_skip_bj01_thin") or 0),
                "n_thin_sized": int((r or {}).get("n_bj01_thin_sized") or 0),
                "n_enter": int((r or {}).get("n_enter") or 0),
                "error": (r or {}).get("error"),
            }
        except Exception as e:
            traceback.print_exc()
            row = {"eq": None, "error": str(e)}
        results[name] = row
        print(f"=== DONE {name} {row} ===", flush=True)

    head_eq = (results.get("head1") or {}).get("eq")
    delta = {}
    for name, row in results.items():
        if name == "head1" or row.get("eq") is None or head_eq is None:
            continue
        delta[name] = round(float(row["eq"]) - float(head_eq), 1)

    payload = {
        "note": "sep26 sequential 1m; after fix size_thin double-tmult + vol median idx",
        "results": results,
        "delta_vs_head1": delta,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\nDELTA vs head1", delta, "wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
