# -*- coding: utf-8 -*-
"""Sep26: re-eval entry lists under carry+h1div baseline.

Variants: bare / head1 / mild_thin(fixed). workers=min(jobs,6).
Logs picks + mid-run thin bug audits. Does NOT change recommend.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
# sniff thin bugs while running (warn; do not raise — compare lists)
os.environ["BT_THIN_STRICT"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = "sep26"
OUT = FLOW / "F_diag_bj01_c1h1_entry_lists_sep26.json"
MAX_WORKERS = 6

# All under carry + h1div; only entry filter differs.
VARIANTS = [
    (
        "bare",
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "",
        },
    ),
    (
        "head1",
        {
            "skip_board_head": 1,
            "bj01_enter_head_skip": True,
            "bj01_thin_mode": "",
        },
    ),
    (
        "mild_thin",
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
        },
    ),
]


def _base_ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "bj01_skip_h1_after_h0_long_div": True,
            "keep_trades": True,
            "stop_at_min_eq": False,
            "bj01_log_picks": True,
        }
    )
    return ov


def _last_eq(tag: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, tag
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
    }


def _trade_quality(tag: str) -> dict:
    tp = FLOW / f"F_trades_{tag}_{LAB}.json"
    trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
    by_r: dict[str, list] = defaultdict(lambda: [0, 0.0])
    wins = losses = 0
    win_pnl = loss_pnl = 0.0
    for t in trades:
        pnl = float(t.get("pnl") or 0)
        reason = str(t.get("reason") or "?")
        by_r[reason][0] += 1
        by_r[reason][1] += pnl
        if pnl >= 0:
            wins += 1
            win_pnl += pnl
        else:
            losses += 1
            loss_pnl += pnl
    n = max(1, len(trades))
    return {
        "n": len(trades),
        "wr": round(wins / n, 3),
        "avg_win": round(win_pnl / max(1, wins), 1),
        "avg_loss": round(loss_pnl / max(1, losses), 1),
        "by_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_r.items(), key=lambda x: x[1][1])
        },
    }


def _list_diff(bare_log: list, other_log: list) -> dict:
    """Compare post-pick inst sets wave-by-wave vs bare."""
    def key(e):
        return (str(e.get("day")), int(e.get("bj_h") or -1))

    bmap = {key(e): e for e in bare_log}
    omap = {key(e): e for e in other_log}
    only_bare = only_other = both = 0
    bare_extra_pnl_proxy = 0  # count waves
    waves = []
    for k in sorted(set(bmap) | set(omap)):
        b = {x["inst"] for x in (bmap.get(k) or {}).get("post") or []}
        o = {x["inst"] for x in (omap.get(k) or {}).get("post") or []}
        only_b = sorted(b - o)
        only_o = sorted(o - b)
        both += len(b & o)
        only_bare += len(only_b)
        only_other += len(only_o)
        if only_b or only_o:
            waves.append(
                {
                    "day": k[0],
                    "bj_h": k[1],
                    "only_bare": only_b,
                    "only_other": only_o,
                    "shared": sorted(b & o),
                }
            )
    return {
        "n_shared_slots": both,
        "n_only_bare": only_bare,
        "n_only_other": only_other,
        "diff_waves_head": waves[:20],
        "n_diff_waves": len(waves),
    }


def _entry_inst_pnl(tag: str) -> dict[str, dict]:
    tp = FLOW / f"F_trades_{tag}_{LAB}.json"
    trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
    by: dict[str, list] = defaultdict(lambda: [0, 0.0])
    for t in trades:
        inst = str(t.get("inst") or "")
        by[inst][0] += 1
        by[inst][1] += float(t.get("pnl") or 0)
    return {
        k: {"n": v[0], "pnl": round(v[1], 1)}
        for k, v in sorted(by.items(), key=lambda x: x[1][1])
    }


def main() -> None:
    jobs = []
    name_by_tag = {}
    for name, overlay in VARIANTS:
        tag = f"A_bj01_c1h1_{name}"
        name_by_tag[tag] = name
        ov = _base_ov()
        ov.update(overlay)
        jobs.append((tag, "A", LAB, ov, "1m"))
        for p in (
            FLOW / f"F_overnight_{tag}_{LAB}_daily.csv",
            FLOW / f"F_trades_{tag}_{LAB}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win(LAB)[1])
    last_ms = ovn._ms(ovn._win(LAB)[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} lab={LAB} stack=carry+h1div", flush=True)

    run: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, _l, _ov, _p = futs[fut]
            name = name_by_tag[tag]
            r = fut.result() or {}
            cell = {
                "tag": tag,
                "n_enter": int(r.get("n_enter") or 0),
                "n_skip_h1": int(r.get("n_skip_bj01_h1_h0div") or 0),
                "n_skip_thin": int(r.get("n_skip_bj01_thin") or 0),
                "n_bug_thin": int(r.get("n_bug_bj01_thin") or 0),
                "error": r.get("error"),
            }
            if not r.get("error"):
                cell.update(_last_eq(tag))
                cell["trade_quality"] = _trade_quality(tag)
                cell["n_pick_waves"] = len(r.get("bj01_pick_log") or [])
            # persist pick log beside trades
            pl = FLOW / f"F_bj01_picks_{tag}_{LAB}.json"
            pl.write_text(
                json.dumps(r.get("bj01_pick_log") or [], ensure_ascii=False, indent=2)
                + "\n",
                encoding="utf-8",
            )
            cell["pick_log"] = str(pl.relative_to(ROOT)).replace("\\", "/")
            run[name] = cell
            print(
                f"DONE {name} eq={cell.get('eq')} bugs={cell.get('n_bug_thin')} "
                f"skip_thin={cell.get('n_skip_thin')} ent={cell.get('n_enter')}",
                flush=True,
            )

    # list diffs vs bare
    bare_log = []
    if "bare" in run and not run["bare"].get("error"):
        bare_log = json.loads(
            (ROOT / run["bare"]["pick_log"]).read_text(encoding="utf-8")
        )
    diffs = {}
    for name in ("head1", "mild_thin"):
        if name not in run or run[name].get("error"):
            continue
        olog = json.loads((ROOT / run[name]["pick_log"]).read_text(encoding="utf-8"))
        diffs[name] = _list_diff(bare_log, olog)

    # insts entered only under mild / only under bare (from trades)
    inst_pnl = {n: _entry_inst_pnl(run[n]["tag"]) for n in run if not run[n].get("error")}
    bare_inst = set(inst_pnl.get("bare", {}))
    mild_inst = set(inst_pnl.get("mild_thin", {}))
    head_inst = set(inst_pnl.get("head1", {}))

    def _sum_pnl(d: dict, keys: set) -> float:
        return round(sum(d[k]["pnl"] for k in keys if k in d), 1)

    payload = {
        "note": (
            "Sep26 under NEW baseline carry+h1div; re-eval entry filters. "
            "mild_thin was previously selected under buggy pick-median vol cut — "
            "do not trust dirty 695."
        ),
        "baseline": "bare + flat_bj_carry_1h + h1div",
        "results": {k: {kk: vv for kk, vv in v.items() if kk != "pick_log"} | {"pick_log": v.get("pick_log")} for k, v in run.items()},
        "list_diff_vs_bare": diffs,
        "trade_inst_sets": {
            "mild_only": {
                "insts": sorted(mild_inst - bare_inst),
                "mild_pnl": _sum_pnl(inst_pnl.get("mild_thin", {}), mild_inst - bare_inst),
            },
            "bare_only": {
                "insts": sorted(bare_inst - mild_inst),
                "bare_pnl": _sum_pnl(inst_pnl.get("bare", {}), bare_inst - mild_inst),
            },
            "head_only_vs_bare": {
                "insts": sorted(head_inst - bare_inst),
                "head_pnl": _sum_pnl(inst_pnl.get("head1", {}), head_inst - bare_inst),
            },
            "bare_only_vs_head": {
                "insts": sorted(bare_inst - head_inst),
                "bare_pnl": _sum_pnl(inst_pnl.get("bare", {}), bare_inst - head_inst),
            },
        },
        "verdict_hint": (
            "Compare eq + trade_quality; inspect list_diff and only_* pnl. "
            "If n_bug_thin>0 under mild_thin → vol-cut still broken."
        ),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    for name, cell in run.items():
        print(
            f"  {name}: eq={cell.get('eq')} wr={((cell.get('trade_quality') or {}).get('wr'))} "
            f"bugs={cell.get('n_bug_thin')} skip_thin={cell.get('n_skip_thin')}",
            flush=True,
        )


if __name__ == "__main__":
    main()
