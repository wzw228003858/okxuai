# -*- coding: utf-8 -*-
"""One-off: bucket existing hold15 le6m trades for Feb/Mar (loss) + Apr (win)."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"


def load(m: str) -> list:
    p = FLOW / f"F_trades_A_bj01_h15_le6m_{m}.json"
    t = json.loads(p.read_text(encoding="utf-8"))
    return t if isinstance(t, list) else (t.get("trades") or [])


def fmt(d: dict) -> dict:
    return {
        k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
        for k, v in sorted(d.items(), key=lambda kv: kv[1]["pnl"])
    }


def bucket(trades: list) -> dict:
    by_r: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_s: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_rs: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        r = str(t.get("reason") or "?")
        s = str(t.get("side") or "?")
        pnl = float(t.get("pnl") or 0)
        by_r[r]["n"] += 1
        by_r[r]["pnl"] += pnl
        by_s[s]["n"] += 1
        by_s[s]["pnl"] += pnl
        by_rs[f"{r}|{s}"]["n"] += 1
        by_rs[f"{r}|{s}"]["pnl"] += pnl
    return {
        "n": len(trades),
        "pnl": round(sum(float(t.get("pnl") or 0) for t in trades), 1),
        "by_reason": fmt(by_r),
        "by_side": fmt(by_s),
        "by_rs": fmt(by_rs),
    }


def row(t: dict) -> dict:
    h = str(t.get("entry_bj") or "")
    return {
        "inst": str(t.get("inst") or "").split("-")[0],
        "side": t.get("side"),
        "reason": t.get("reason"),
        "pnl": round(float(t.get("pnl") or 0), 1),
        "h": h[11:13] if len(h) >= 13 else "",
        "day": t.get("day"),
        "rr": round(float(t.get("rank_ret") or 0), 4),
        "hold_h": t.get("hold_h"),
    }


def sl_hour(trades: list) -> dict:
    d: dict = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        if t.get("reason") != "sl":
            continue
        h = str(t.get("entry_bj") or "")[11:13]
        k = f"{h}|{t.get('side')}"
        d[k]["n"] += 1
        d[k]["pnl"] += float(t.get("pnl") or 0)
    return fmt(d)


def main() -> None:
    out = {}
    for m in ("feb26", "mar26", "apr26"):
        tr = load(m)
        out[m] = {
            "bucket": bucket(tr),
            "killers": [row(t) for t in sorted(tr, key=lambda x: float(x.get("pnl") or 0))[:10]],
            "winners": [row(t) for t in sorted(tr, key=lambda x: -float(x.get("pnl") or 0))[:8]],
            "sl_hour": sl_hour(tr),
        }
    dest = FLOW / "F_diag_bj01_hold15_loss_months.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("wrote", dest)


if __name__ == "__main__":
    main()
