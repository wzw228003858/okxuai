# -*- coding: utf-8 -*-
"""处理 h60：第一次进账同批 11 笔上拆形状 + 找踢误杀 thr。

样本/标签：F_probe_bj01_h60_orig11_seed_similar.json + F_trades_A_bj01_sm_h60_*
目标：keep_miskill=0，尽量留 saved，合计Δ>0；参数须能映射到现有 ct_shape_*。
"""
from __future__ import annotations

import json
import os
import sys
from itertools import product
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402
from _tmp_h60_shape_split import feats_at_fire, load_bars  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_h60"
SRC = FLOW / "F_probe_bj01_h60_orig11_seed_similar.json"
OUT = FLOW / "F_probe_bj01_h60_orig11_process.json"
HOUR, MIN = 3_600_000, 60_000


def main() -> None:
    base = json.loads(SRC.read_text(encoding="utf-8"))
    tag_by = {(r["lab"], r["sym"]): r for r in base["rows"]}

    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows: list[dict] = []

    months = sorted({r["lab"] for r in base["rows"]})
    for lab in months:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            if str(t.get("reason")) != "ct_shape":
                continue
            sym = str(t["inst"]).split("-")[0]
            meta = tag_by.get((lab, sym))
            if not meta:
                continue
            em = int(t["entry_ts"])
            fire_bar = (int(t["exit_ts"]) // MIN) * MIN
            entry = float(t["entry_px"])
            by = load_bars(ib, str(t["inst"]), em, fire_bar + HOUR)
            f = feats_at_fire(by, entry, em, fire_bar)
            row = {
                "lab": lab,
                "sym": sym,
                "tag": meta["tag"],
                "delta": meta["delta"],
                "block_pnl": meta["block_pnl"],
                "noblock_pnl": meta["noblock_pnl"],
                "noblock_reason": meta["noblock_reason"],
                "entry_bj": t.get("entry_bj"),
                "exit_bj": t.get("exit_bj"),
                **f,
            }
            rows.append(row)
            print(
                f"{meta['tag']:7} {lab} {sym:8} Δ={meta['delta']:+7.1f} "
                f"hold={f.get('hold_m')} mae={f.get('mae')} rc={f.get('rc')} "
                f"depth={f.get('depth')} bounce={f.get('bounce')} "
                f"netL={f.get('net_last')} downs={f.get('downs')}",
                flush=True,
            )

    saved = [r for r in rows if r["tag"] == "saved" and r.get("ok")]
    mis = [r for r in rows if r["tag"] == "miskill" and r.get("ok")]

    def rng(xs, k):
        vs = sorted(float(r[k]) for r in xs if r.get(k) is not None)
        return {
            "min": round(vs[0], 5),
            "p50": round(vs[len(vs) // 2], 5),
            "max": round(vs[-1], 5),
        }

    keys = ["hold_m", "mae", "rc", "depth", "bounce", "net_last", "downs", "mae_gap", "peak"]
    print("--- ranges ---", flush=True)
    for k in keys:
        print(f"  saved {k}: {rng(saved, k)}", flush=True)
        print(f"  mis   {k}: {rng(mis, k)}", flush=True)

    # thr grid mapped to engine knobs where possible
    mae_thr = [0.03, 0.035, 0.04, 0.045, 0.05, 0.055, 0.06]
    bounce_thr = [0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 1.0]
    depth_thr = [0.0, 0.85, 0.88, 0.90, 0.92, 0.95]
    net_last_thr = [0.02, 0.022, 0.025, 0.03]
    downs_thr = [15, 16, 17, 18]
    hold_max = [40, 45, 50, 55, 60]
    rc_thr = [-0.03, -0.035, -0.04, -0.045, -0.05]

    hits = []
    for mae, bo, dep, nl, dn, hm, rc in product(
        mae_thr, bounce_thr, depth_thr, net_last_thr, downs_thr, hold_max, rc_thr
    ):
        def pred(r, mae=mae, bo=bo, dep=dep, nl=nl, dn=dn, hm=hm, rc=rc):
            return (
                float(r["mae"]) >= mae - 1e-15
                and float(r["bounce"]) <= bo + 1e-15
                and float(r["depth"]) >= dep - 1e-15
                and float(r["net_last"]) >= nl - 1e-15
                and int(r["downs"]) >= dn
                and float(r["hold_m"]) <= hm + 1e-15
                and float(r["rc"]) <= rc + 1e-15
            )

        keep = [r for r in rows if r.get("ok") and pred(r)]
        km = sum(1 for r in keep if r["tag"] == "miskill")
        if km:
            continue
        ks = sum(1 for r in keep if r["tag"] == "saved")
        dsum = sum(float(r["delta"]) for r in keep)
        if ks == 0:
            continue
        hits.append(
            {
                "mae": mae,
                "bounce": bo,
                "depth": dep,
                "net_last": nl,
                "downs": dn,
                "hold_max": hm,
                "rc": rc,
                "keep_saved": ks,
                "keep_miskill": 0,
                "sum_delta": round(dsum, 2),
                "syms": [r["sym"] for r in keep],
                # engine mapping note
                "engine": {
                    "ct_shape_min_mae": mae,
                    "ct_shape_max_bounce": 0.0 if bo >= 0.99 else bo,
                    "ct_shape_min_depth": dep,
                    "ct_shape_net_last": nl,
                    "ct_shape_win_down": dn,
                    "ct_shape_max_hold_min": hm,
                    "ct_shape_close_rc": -rc if rc < 0 else rc,
                },
            }
        )

    hits.sort(key=lambda x: (-x["keep_saved"], -x["sum_delta"]))
    pos = [h for h in hits if h["sum_delta"] > 0]
    pos.sort(key=lambda x: (-x["keep_saved"], -x["sum_delta"]))

    # also: single-feature separators
    separators = []
    for k in keys:
        s_vs = [float(r[k]) for r in saved]
        m_vs = [float(r[k]) for r in mis]
        separators.append(
            {
                "feat": k,
                "saved_min": min(s_vs),
                "saved_max": max(s_vs),
                "mis_min": min(m_vs),
                "mis_max": max(m_vs),
                "disjoint": max(s_vs) < min(m_vs) or max(m_vs) < min(s_vs),
            }
        )

    best = pos[0] if pos else (hits[0] if hits else None)
    verdict = "NO_RULE"
    if best and best["keep_miskill"] == 0 and best["sum_delta"] > 0:
        verdict = "CANDIDATE"
    if best and best["keep_saved"] == len(saved) and best["keep_miskill"] == 0:
        verdict = "STRICT_PASS"

    payload = {
        "note": (
            "h60 处理：orig11 同批成交形状拆分 + thr 网格。"
            "合格候选=误杀0 且 合计Δ>0；严格=再加救到全留。"
        ),
        "n": len(rows),
        "n_saved": len(saved),
        "n_miskill": len(mis),
        "base_sum_delta": base.get("sum_delta"),
        "saved_range": {k: rng(saved, k) for k in keys},
        "miskill_range": {k: rng(mis, k) for k in keys},
        "separators": separators,
        "n_zero_mis": len(hits),
        "n_positive": len(pos),
        "verdict": verdict,
        "best": best,
        "top10": pos[:10] if pos else hits[:10],
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("---", flush=True)
    print(
        f"zero_mis={len(hits)} positive={len(pos)} verdict={verdict}",
        flush=True,
    )
    if best:
        print(
            f"BEST keepS={best['keep_saved']}/{len(saved)} Δ={best['sum_delta']:+.1f} "
            f"syms={best['syms']}",
            flush=True,
        )
        print(f"  engine={best['engine']}", flush=True)
    print(f"-> {OUT.name}", flush=True)


if __name__ == "__main__":
    main()
