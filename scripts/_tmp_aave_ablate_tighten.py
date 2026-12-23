# -*- coding: utf-8 -*-
"""Ablate tighten gates on the 26 loose aave fires (keep_trades paths)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
LOOSE = FLOW / "F_probe_bj01_aave_exit_wifseed_screen.json"
OUT = FLOW / "F_probe_bj01_aave_ablate_tighten.json"
HOUR = 3_600_000
MIN = 60_000


def bj_ms(s: str) -> int:
    dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def bars(ib, inst, em, exit_ms):
    by = {}
    href = (em // HOUR) * HOUR
    while href <= (exit_ms // HOUR) * HOUR:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                pass
        href += HOUR
    return by


def feats(by, entry_px, em, exit_ms):
    peak = mae = 0.0
    soft_hold = None
    dump_ts = None
    mae_before_dump = 0.0
    fire_ts = None
    tt = em
    while tt <= exit_ms:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = h / entry_px - 1.0
        adv = (entry_px - l) / entry_px
        rc = c / entry_px - 1.0
        if fav > peak:
            peak = fav
            if soft_hold is None and peak >= 0.01:
                soft_hold = (tt - em) // MIN + 1
        mae = max(mae, adv)
        if dump_ts is None:
            mae_before_dump = mae
            if rc <= -0.01:
                dump_ts = tt
        if dump_ts and fire_ts is None and rc <= -0.05:
            fire_ts = tt
            break
        tt += MIN
    return {
        "soft_peak_hold_m": soft_hold,
        "dump_hold_m": (dump_ts - em) // MIN + 1 if dump_ts else None,
        "mae_before_dump_pct": round(mae_before_dump * 100, 3),
        "fire_hold_m": (fire_ts - em) // MIN + 1 if fire_ts else None,
        "peak_pct": round(peak * 100, 3),
    }


def pass_gate(f, soft_min=None, dump_min=None, mae_max=None):
    if soft_min is not None:
        if f["soft_peak_hold_m"] is None or f["soft_peak_hold_m"] < soft_min:
            return False
    if dump_min is not None:
        if f["dump_hold_m"] is None or f["dump_hold_m"] < dump_min:
            return False
    if mae_max is not None:
        if f["mae_before_dump_pct"] is None or f["mae_before_dump_pct"] > mae_max * 100:
            return False
    return True


def main():
    loose = json.loads(LOOSE.read_text(encoding="utf-8"))
    hits = loose["all_hits"]
    # need entry_px from trades
    px_map = {}
    for lab in set(h["lab"] for h in hits):
        p = FLOW / f"F_trades_A_bj01_sm_slv06_wifseed_{lab}.json"
        for t in json.loads(p.read_text(encoding="utf-8")):
            key = (lab, t.get("inst"), t.get("entry_bj"))
            px_map[key] = float(t["entry_px"])
            xt = float(t["exit_ts"])
            if xt < 1e12:
                xt *= 1000
            px_map[key + ("exit",)] = int(xt)

    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows = []
    for h in hits:
        key = (h["lab"], h["inst"], h["entry_bj"])
        px = px_map.get(key)
        xt = px_map.get(key + ("exit",))
        if not px or not xt:
            print("MISSING", key)
            continue
        em = bj_ms(h["entry_bj"]) // MIN * MIN
        by = bars(ib, h["inst"], em, xt)
        f = feats(by, px, em, xt)
        rows.append({**h, "feat": f})
        print(h["tag"][:3], h["lab"], h["inst"].split("-")[0], f, flush=True)

    variants = {
        "soft8": dict(soft_min=8),
        "dump120": dict(dump_min=120),
        "dump150": dict(dump_min=150),
        "dump180": dict(dump_min=180),
        "mae12": dict(mae_max=0.012),
        "mae15": dict(mae_max=0.015),
        "mae20": dict(mae_max=0.020),
        "soft8_dump120": dict(soft_min=8, dump_min=120),
        "soft8_mae15": dict(soft_min=8, mae_max=0.015),
        "dump120_mae15": dict(dump_min=120, mae_max=0.015),
        "soft8_dump180_mae12": dict(soft_min=8, dump_min=180, mae_max=0.012),
    }
    summary = {}
    for name, kw in variants.items():
        kept = [r for r in rows if pass_gate(r["feat"], **kw)]
        mis = [r for r in kept if r["tag"] == "MISKILL"]
        sav = [r for r in kept if r["tag"] == "saved_base_loss"]
        summary[name] = {
            "fire": len(kept),
            "miskill": len(mis),
            "saved": len(sav),
            "miskill_left": [
                f"{m['lab']} {m['inst'].split('-')[0]} {m['base_pnl']}" for m in mis
            ],
            "aave_kept": any(
                r["inst"] == "AAVE-USDT-SWAP" and r["lab"] == "jan25" for r in kept
            ),
            "link_kept": any(
                r["inst"] == "LINK-USDT-SWAP" and r["lab"] == "jan25" for r in kept
            ),
        }
        print(
            f"{name}: fire={len(kept)} mis={len(mis)} saved={len(sav)} "
            f"AAVE={summary[name]['aave_kept']} LINK={summary[name]['link_kept']} "
            f"left={summary[name]['miskill_left']}",
            flush=True,
        )

    payload = {
        "n_loose": len(rows),
        "feat_rows": [
            {
                "lab": r["lab"],
                "inst": r["inst"],
                "tag": r["tag"],
                "base_pnl": r["base_pnl"],
                "feat": r["feat"],
            }
            for r in rows
        ],
        "summary": summary,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
