# -*- coding: utf-8 -*-
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
FLOW = Path("runs/bt_flows")
for lab in ["feb26", "mar26", "aug26"]:
    p = FLOW / f"F_trades_A_bj01_dd6b_diag_{lab}.json"
    if not p.exists():
        print(lab, "NO TRADES")
        continue
    t = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(t, dict):
        t = t.get("trades") or []
    by = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for x in t:
        et = int(x.get("entry_ts") or 0)
        h = datetime.fromtimestamp(et / 1000, BJ).hour if et else -1
        key = (h, str(x.get("side")), str(x.get("reason")))
        by[key]["n"] += 1
        by[key]["pnl"] += float(x.get("pnl") or 0)
    print("==", lab, "n", len(t))
    for (h, s, r), v in sorted(by.items(), key=lambda kv: kv[1]["pnl"]):
        if -30 < v["pnl"] < 80:
            continue
        print(
            f"  H{h} {s:5} {r:20} n={v['n']} pnl={v['pnl']:.1f}"
        )
    sl = [x for x in t if str(x.get("reason")) == "sl"]
    top = sorted(sl, key=lambda z: float(z.get("pnl") or 0))[:8]
    print(
        "  SL top:",
        [
            (
                str(x.get("inst") or "").split("-")[0],
                x.get("side"),
                round(float(x.get("pnl") or 0), 1),
                round(float(x.get("rank_ret") or 0), 3),
                datetime.fromtimestamp(int(x.get("entry_ts") or 0) / 1000, BJ).strftime(
                    "%m-%d %H"
                ),
            )
            for x in top
        ],
    )
