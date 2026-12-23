# -*- coding: utf-8 -*-
"""Resume incomplete jobs from rank-vs-amp probe. Recommend/ledger untouched."""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_WORKERS"] = os.environ.get("BT_WORKERS") or "8"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

# reuse knife defs
import _bt_probe_bj01_rank_vs_amp as probe  # noqa: E402

FLOW = probe.FLOW
OUT = probe.OUT
MONTHS = probe.MONTHS
MONTH_END = probe.MONTH_END
BASE_REF = probe.BASE_REF
KNIVES = probe.KNIVES
BASE_OV = probe.BASE_OV
WORKERS = max(1, min(8, int(os.environ.get("BT_WORKERS") or 8)))

# Finished early-ruin paths that still count as complete jobs (prior DONE).
KNOWN_COMPLETE = {
    ("p1only", "jan26"): 87.6,  # died mid-month; job finished
}


def _csv_state(name: str, lab: str) -> tuple[float | None, str, int]:
    p = FLOW / f"F_overnight_A_bj01_rva_{name}_{lab}_daily.csv"
    if not p.exists():
        return None, "", 0
    rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
    if not rows:
        return None, "", 0
    keys = list(rows[0].keys())
    return float(rows[-1][keys[1]]), str(rows[-1][keys[0]]), len(rows)


def _is_complete(name: str, lab: str) -> bool:
    if (name, lab) in KNOWN_COMPLETE:
        eq, end, n = _csv_state(name, lab)
        if eq is not None and abs(eq - KNOWN_COMPLETE[(name, lab)]) < 1.0:
            return True
    eq, end, n = _csv_state(name, lab)
    if eq is None:
        return False
    return end == MONTH_END[lab] and n >= 27


def _collect_all() -> dict:
    got: dict[str, dict] = {}
    for name, _ in KNIVES:
        got[name] = {}
        for lab in MONTHS:
            eq, end, n = _csv_state(name, lab)
            if eq is None:
                continue
            complete = _is_complete(name, lab)
            if not complete and (name, lab) not in KNOWN_COMPLETE:
                # still allow known early complete via eq match above
                if end != MONTH_END[lab]:
                    continue
            ref = BASE_REF[lab]
            got[name][lab] = {
                "eq": round(eq, 1),
                "end": end,
                "complete": complete or end == MONTH_END[lab] or (name, lab) in KNOWN_COMPLETE,
                "ref_base": ref,
                "delta_vs_base": round(eq - ref, 1),
            }
    # force p1only jan if present
    if ("p1only", "jan26") in KNOWN_COMPLETE:
        eq, end, n = _csv_state("p1only", "jan26")
        if eq is not None:
            got.setdefault("p1only", {})["jan26"] = {
                "eq": round(eq, 1),
                "end": end,
                "complete": True,
                "ref_base": BASE_REF["jan26"],
                "delta_vs_base": round(eq - BASE_REF["jan26"], 1),
            }
    return got


def main() -> None:
    todo: list[tuple[str, str, dict]] = []
    for name, kov in KNIVES:
        for lab in MONTHS:
            if _is_complete(name, lab):
                continue
            todo.append((name, lab, kov))

    print(
        f"resume incomplete={len(todo)} workers={WORKERS} "
        f"todo={[(n, l) for n, l, _ in todo]}",
        flush=True,
    )
    if not todo:
        print("nothing to resume", flush=True)
    else:
        base = dict(ovn.BASE_A)
        jobs = []
        for name, lab, kov in todo:
            tag = f"A_bj01_rva_{name}"
            ov = apply_spec_to_bt_kwargs(dict(base), get_spec("off"))
            ov.update(BASE_OV)
            ov.update(kov)
            p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            jobs.append((tag, "A", lab, ov, "1m"))

        t0 = time.perf_counter()
        wins = [ovn._win(j[2]) for j in jobs]
        keep = min(ovn._ms(w[1]) for w in wins)
        last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
        with ProcessPoolExecutor(
            max_workers=min(WORKERS, len(jobs)),
            initializer=ovn._init,
            initargs=(keep, last),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                r = fut.result()
                print(
                    "DONE",
                    r.get("key"),
                    "eq",
                    r.get("equity_end"),
                    "err",
                    r.get("error"),
                    flush=True,
                )
        print(f"wall={time.perf_counter() - t0:.0f}s", flush=True)

    got = _collect_all()
    print("\n=== FULL TABLE (resume merged) ===", flush=True)
    print(
        "knife".ljust(8) + "".join(m.ljust(16) for m in MONTHS) + "sumΔ",
        flush=True,
    )
    rows_out = {}
    for name, _ in KNIVES:
        cells = got.get(name) or {}
        parts = [name.ljust(8)]
        sum_d = 0.0
        n_d = 0
        row = {}
        for m in MONTHS:
            c = cells.get(m)
            if not c:
                parts.append("MISS".ljust(16))
                row[m] = None
                continue
            d = c["delta_vs_base"]
            mark = "" if c.get("complete") else "~"
            parts.append(f"{c['eq']:.0f}({d:+.0f}){mark}".ljust(16))
            sum_d += d
            n_d += 1
            row[m] = c
        parts.append(f"{sum_d:+.1f}" if n_d == len(MONTHS) else " partial")
        print("".join(parts), flush=True)
        rows_out[name] = {
            "months": row,
            "sum_delta": round(sum_d, 1) if n_d == len(MONTHS) else None,
        }

    payload = {
        "note": "rank-vs-amp probe resumed; recommend/ledger untouched",
        "months": MONTHS,
        "base_ref": BASE_REF,
        "knives": {k: v for k, v in KNIVES},
        "results": rows_out,
        "resumed": [(n, l) for n, l, _ in todo],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
