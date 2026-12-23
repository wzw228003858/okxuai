# -*- coding: utf-8 -*-
"""h60-style precision screen on the 2h CRV shape. Round gates. Must still hit CRV."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_crv_pin_prec.json"
HOUR = 3_600_000

FILES = {"jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json"}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab != "jan25":
        FILES[lab] = p


def _bars(rows):
    out = {}
    for r in rows:
        try:
            out[int(float(r[0]))] = (float(r[2]), float(r[4]))
        except Exception:
            continue
    return out


def _at(bars, entry, t0, hours):
    end = t0 + hours * HOUR
    peak = 0.0
    peak_ts = t0
    last_c = None
    tt = (t0 // 60_000) * 60_000
    while tt < end:
        got = bars.get(tt)
        if got and got[1] > 0:
            h, c = got
            fav = h / entry - 1.0
            if fav > peak:
                peak = fav
                peak_ts = tt
            last_c = c
        tt += 60_000
    if last_c is None:
        return None
    return {
        "peak": peak,
        "peak_min": (peak_ts - t0) / 60_000,
        "rc": last_c / entry - 1.0,
        "giveback": peak - (last_c / entry - 1.0),
    }


def main() -> None:
    by_inst = defaultdict(list)
    n_long = 0
    for lab, path in FILES.items():
        for t in json.loads(path.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            row = dict(t)
            row["lab"] = lab
            by_inst[str(t["inst"])].append(row)
    shape = []
    for inst, group in by_inst.items():
        bars = _bars(load_stored_candles(inst, "1m"))
        for t in group:
            entry = float(t.get("entry_px") or 0)
            t0 = int(t["entry_ts"])
            t1 = int(t["exit_ts"])
            if entry <= 0 or t1 <= t0 + 2 * HOUR:
                continue
            feat = _at(bars, entry, t0, 2)
            if not feat:
                continue
            if not (feat["peak_min"] <= 30 and 0.01 <= feat["peak"] < 0.03):
                continue
            shape.append(
                {
                    "inst": inst.split("-")[0],
                    "entry": t.get("entry_bj"),
                    "pnl": float(t.get("pnl") or 0),
                    "reason": t.get("reason"),
                    "crv": inst.startswith("CRV") and str(t.get("entry_bj") or "").startswith("2025-01-20"),
                    **feat,
                }
            )
    wins = [r for r in shape if r["pnl"] > 0]
    loses = [r for r in shape if r["pnl"] <= 0]
    crv = next(r for r in shape if r["crv"])

    def score(name, pred):
        hit = [r for r in shape if pred(r)]
        if not any(r["crv"] for r in hit):
            return None
        w = [r for r in hit if r["pnl"] > 0]
        l = [r for r in hit if r["pnl"] <= 0]
        return {
            "name": name,
            "hit": len(hit),
            "n_win": len(w),
            "n_lose": len(l),
            "win_pnl": round(sum(r["pnl"] for r in w), 1),
            "lose_pnl": round(sum(r["pnl"] for r in l), 1),
            "wins": [f"{r['inst']} {r['entry']} +{r['pnl']:.1f} gb={r['giveback']:.4f}" for r in w[:8]],
        }

    rows = []
    for gb in (0.002, 0.005, 0.008, 0.01, 0.015, 0.02, 0.03):
        e = score(f"gb<={gb}", lambda r, gb=gb: r["giveback"] <= gb + 1e-12)
        if e:
            rows.append(e)
    for rc in (0.0, 0.005, 0.01, 0.015, 0.02):
        e = score(f"rc>={rc}", lambda r, rc=rc: r["rc"] >= rc - 1e-12)
        if e:
            rows.append(e)
    for gb, rc in ((0.005, 0.01), (0.005, 0.015), (0.01, 0.01), (0.01, 0.015), (0.015, 0.0)):
        e = score(
            f"gb<={gb} & rc>={rc}",
            lambda r, gb=gb, rc=rc: r["giveback"] <= gb + 1e-12 and r["rc"] >= rc - 1e-12,
        )
        if e:
            rows.append(e)
    rows.sort(key=lambda a: (a["n_win"], -a["n_lose"], -a["lose_pnl"]))
    out = {
        "note": "Parent: long still open at 2h, peak in first 30m and in [1%, 3%). Round gates. Must include 2025-01-20 CRV.",
        "n_long": n_long,
        "shape": {"n": len(shape), "win": len(wins), "lose": len(loses)},
        "crv": {k: crv[k] for k in ("peak", "peak_min", "rc", "giveback", "pnl")},
        "screen": rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"shape n={len(shape)} W={len(wins)} L={len(loses)} "
        f"crv_gb={crv['giveback']:.4f} crv_rc={crv['rc']:.4f}",
        flush=True,
    )
    for a in rows:
        print(
            f"  {a['name']}: L{a['n_lose']} W{a['n_win']} "
            f"lose_pnl={a['lose_pnl']} win_pnl={a['win_pnl']} {a['wins']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
