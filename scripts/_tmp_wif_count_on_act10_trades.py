# -*- coding: utf-8 -*-
"""Offline: on act10p70 keep_trades longs, count how many would hit wif mae6."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
MONTHS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
    "oct25",
    "nov25",
    "dec25",
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
_CACHE: dict[str, dict[int, tuple]] = {}


def load_map(inst: str):
    if inst not in _CACHE:
        by = {}
        for r in load_stored_candles(inst, "1m") or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        _CACHE[inst] = by
        print(f"  1m {inst} n={len(by)}", flush=True)
    return _CACHE[inst]


def would_fire(inst: str, entry_px: float, em: int, exit_ms: int) -> tuple[bool, int | None]:
    by = load_map(inst)
    peak = mae = mae60 = 0.0
    reclaim = False
    end60 = em + 60 * 60_000
    # scan until baseline exit (causal: only path that existed while held)
    tt = em
    end = min(exit_ms, em + 48 * 3600_000)
    while tt <= end:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h, l, c = got[1], got[2], got[3]
            peak = max(peak, h / entry_px - 1.0)
            mae = max(mae, (entry_px - l) / entry_px)
            if tt < end60:
                mae60 = max(mae60, (entry_px - l) / entry_px)
            if c >= entry_px - 1e-15:
                reclaim = True
            if peak >= 0.005 - 1e-15 or reclaim:
                return False, None
            if (
                tt >= em + 59 * 60_000
                and peak < 0.005 - 1e-15
                and mae >= 0.06 - 1e-15
                and mae60 >= 0.02 - 1e-15
                and (c / entry_px - 1.0) < 0
                and not reclaim
            ):
                return True, tt
        tt += 60_000
    return False, None


def main() -> None:
    n_long = 0
    n_hit = 0
    by_lab: dict[str, int] = {}
    hits = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_A_bj01_sm_slv06_act10p70_{lab}.json"
        if not p.exists():
            print(f"missing {p.name}", flush=True)
            continue
        rows = json.loads(p.read_text(encoding="utf-8"))
        lab_n = 0
        for t in rows:
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            et = float(t["entry_ts"])
            xt = float(t["exit_ts"])
            if et < 1e12:
                et *= 1000
                xt *= 1000
            em = int(et) // 60_000 * 60_000
            ok, fire_t = would_fire(
                str(t["inst"]), float(t["entry_px"]), em, int(xt)
            )
            if ok:
                n_hit += 1
                lab_n += 1
                hits.append(
                    {
                        "lab": lab,
                        "inst": t["inst"],
                        "entry_bj": t.get("entry_bj"),
                        "base_reason": t.get("reason"),
                        "base_pnl": t.get("pnl"),
                        "fire_bj": None,
                    }
                )
        by_lab[lab] = lab_n
        print(f"{lab}: long={sum(1 for t in rows if t.get('side')=='long')} wif_would={lab_n}", flush=True)
    print(f"TOTAL long={n_long} wif_would_fire={n_hit}", flush=True)
    print("by_lab", by_lab, flush=True)
    out = FLOW / "F_probe_bj01_wif_exit_act10path_count.json"
    out.write_text(
        json.dumps(
            {"note": "offline on act10p70 trades path until baseline exit", "n_long": n_long, "n_hit": n_hit, "by_lab": by_lab, "hits": hits[:200]},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {out}", flush=True)


if __name__ == "__main__":
    main()
