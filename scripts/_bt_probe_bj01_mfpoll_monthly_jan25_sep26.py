# -*- coding: utf-8 -*-
"""台账月表对照：现基线 fade3 + 洗空按已收盘 1 分钟看（major_flat_poll）。

打板默认关掉小时内补仓，洗空只在整点触发，整点价还用了开仓价。
这里每 30 秒用已收盘 1 分钟重看，整点平仓改用该小时 1H 开盘。
每月重开 500。不改台账/实盘。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _bt_probe_bj01_fade3_exit_monthly_jan25_sep26 as base  # noqa: E402

FLOW = base.FLOW
OUT = FLOW / "F_probe_bj01_mfpoll_monthly_jan25_sep26.json"
TAG = "A_bj01_sm_slv06_mfpoll"
NOTE = (
    "2026-10-19 major_flat_poll 叠 fade3 基线。洗空每 30 秒用已收盘 1 分钟看，"
    "整点平仓用该小时 1H 开盘而不是开仓价。每月重开 500。对照 fade3 探针月表。不改台账/实盘。"
)
FADE = json.loads(
    (FLOW / "F_probe_bj01_fade3_exit_monthly_jan25_sep26.json").read_text(encoding="utf-8")
)
REF = {lab: float(FADE["by_month"][lab]["eq"]) for lab in base.MONTHS}


def _ov() -> dict:
    ov = base._ov()
    ov["major_flat_poll"] = True
    ov["keep_trades"] = False
    return ov


def main() -> None:
    base.TAG = TAG
    ov = _ov()
    assert ov.get("major_flat_poll") is True
    assert ov.get("fade3_exit") is True
    jobs = []
    for lab in base.MONTHS:
        if base._csv_ok(TAG, lab):
            continue
        jobs.append((TAG, "A", lab, ov, "1m"))
    workers = base._workers(len(jobs) or 1)
    keep_ms = base.ovn._ms(base.ovn._win(base.MONTHS[0])[1])
    last_ms = base.ovn._ms(base.ovn._win(base.MONTHS[-1])[2]) - base.ovn.bt.HOUR_MS
    print(
        f"jobs={len(jobs)} workers={workers} knife=major_flat_poll "
        f"vs fade3 sum={sum(REF.values()):.1f}",
        flush=True,
    )
    by: dict[str, dict] = {}
    for lab in base.MONTHS:
        if base._csv_ok(TAG, lab):
            le = base._last_eq(TAG, lab)
            by[lab] = {
                **le,
                "base_eq": REF[lab],
                "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                "cached": True,
            }
    if jobs:
        from concurrent.futures import ProcessPoolExecutor, as_completed

        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=base.ovn._init,
            initargs=(keep_ms, last_ms),
        ) as ex:
            futs = {ex.submit(base.ovn._run_one, j): j for j in jobs}
            for fut in as_completed(futs):
                tag, _b, lab, _ovk, _p = futs[fut]
                try:
                    r = fut.result()
                    if r.get("error"):
                        raise RuntimeError(str(r.get("error")))
                    if not base._csv_ok(tag, lab):
                        raise RuntimeError(
                            f"csv incomplete {tag}/{lab} last={base._last_eq(tag, lab).get('end')}"
                        )
                    le = base._last_eq(tag, lab)
                    row = {
                        **le,
                        "n_enter": int(r.get("n_enter") or 0),
                        "n_sl": int(r.get("n_sl") or 0),
                        "n_trail": int(r.get("n_trail") or 0),
                        "n_major_flat": int(r.get("n_major_flat") or 0),
                        "n_fade3_exit": int(r.get("n_fade3_exit") or 0),
                        "base_eq": REF[lab],
                        "delta": round(float(le["eq"]) - float(REF[lab]), 1),
                    }
                    by[lab] = row
                    print(
                        f"  mf/{lab} eq={row['eq']}({row['dd']}) "
                        f"vs {row['base_eq']} Δ={row['delta']:+.1f} "
                        f"flat={row['n_major_flat']} ent={row['n_enter']}",
                        flush=True,
                    )
                except Exception as e:
                    by[lab] = {"error": str(e)}
                    print(f"  FAIL mf/{lab}: {e}", flush=True)

    done = [lab for lab in base.MONTHS if by.get(lab, {}).get("eq") is not None]
    summary: dict = {"by_month": by, "done": done, "note": NOTE}
    if done:
        eqs = [float(by[lab]["eq"]) for lab in done]
        deltas = {lab: float(by[lab]["delta"]) for lab in done}
        worst = min(done, key=lambda lab: deltas[lab])
        summary.update(
            {
                "sum_new": round(sum(eqs), 1),
                "sum_base": round(sum(REF[lab] for lab in done), 1),
                "sum_delta": round(sum(eqs) - sum(REF[lab] for lab in done), 1),
                "chain_new": round(base._chain(eqs), 1) if len(done) == len(base.MONTHS) else None,
                "chain_base": round(base._chain([REF[m] for m in base.MONTHS]), 1),
                "worst": {"lab": worst, "delta": round(deltas[worst], 1)},
                "n_major_flat": sum(int(by[lab].get("n_major_flat") or 0) for lab in done),
            }
        )
        print(
            f"== mf sum={summary['sum_new']} Δ={summary['sum_delta']:+.1f} "
            f"chain={summary.get('chain_new')} worst={worst}{deltas[worst]:+.1f} "
            f"flats={summary['n_major_flat']} done={len(done)}/{len(base.MONTHS)}",
            flush=True,
        )
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
