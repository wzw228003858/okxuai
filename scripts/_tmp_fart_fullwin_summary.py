# -*- coding: utf-8 -*-
import csv
import json
from pathlib import Path

FLOW = Path(r"D:/okxuai/runs/bt_flows")
jp = FLOW / "F_probe_bj01_fart_exit_jan25_sep26.json"
print("json exists", jp.exists())
if jp.exists():
    d = json.loads(jp.read_text(encoding="utf-8"))
    print(
        "n_ok",
        d.get("n_ok"),
        "sum",
        d.get("sum_eq"),
        "ledger",
        d.get("sum_ledger"),
        "d",
        d.get("sum_delta"),
        "chain",
        d.get("chain"),
        "worst",
        d.get("worst_delta"),
        "n_fart",
        d.get("n_fart_exit_total"),
    )
    for lab, row in (d.get("by_lab") or {}).items():
        if "error" in row:
            print("ERR", lab, row["error"])
            continue
        print(
            f"{lab}\t{row.get('eq')}\t{row.get('ledger_eq')}\t"
            f"{row.get('delta'):+.1f}\t{row.get('n_fart_exit')}"
        )
    print("hits", len(d.get("all_fart_exits") or []))
    for h in d.get("all_fart_exits") or []:
        print(h)
else:
    REF = {
        "jan25": 1122.8,
        "feb25": 810.9,
        "mar25": 303.5,
        "apr25": 761.7,
        "may25": 519.3,
        "jun25": 683.0,
        "jul25": 1737.6,
        "aug25": 357.0,
        "sep25": 465.9,
        "oct25": 921.2,
        "nov25": 468.2,
        "dec25": 706.2,
        "jan26": 1512.0,
        "feb26": 465.8,
        "mar26": 582.2,
        "apr26": 1240.1,
        "may26": 1436.4,
        "jun26": 1520.4,
        "jul26": 865.7,
        "aug26": 442.2,
        "sep26": 621.5,
    }
    eqs = []
    deltas = []
    nf = 0
    all_hits = []
    by = {}
    for m in REF:
        p = FLOW / f"F_overnight_A_bj01_sm_slv06_fart_{m}_daily.csv"
        last = None
        with p.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                last = row
        eq = round(float(last["已实现权益"]), 1)
        dlt = round(eq - REF[m], 1)
        tp = FLOW / f"F_trades_A_bj01_sm_slv06_fart_{m}.json"
        hits = []
        if tp.exists():
            rows = json.loads(tp.read_text(encoding="utf-8"))
            for r in rows:
                if r.get("reason") == "fart_exit":
                    hits.append(
                        {
                            "lab": m,
                            "inst": r.get("inst"),
                            "side": r.get("side"),
                            "pnl": r.get("pnl"),
                            "entry_bj": r.get("entry_bj"),
                            "exit_bj": r.get("exit_bj"),
                        }
                    )
        n = len(hits)
        nf += n
        all_hits.extend(hits)
        print(f"{m}\t{eq}\t{REF[m]}\t{dlt:+.1f}\tn_fart={n}\tend={last.get('日期')}")
        eqs.append(eq)
        deltas.append(dlt)
        by[m] = {
            "eq": eq,
            "ledger_eq": REF[m],
            "delta": dlt,
            "n_fart_exit": n,
            "end": last.get("日期"),
            "fart_exit_trades": hits,
        }
    x = 500.0
    for e in eqs:
        x *= e / 500.0
    summary = {
        "note": "rebuilt from disk after terminal log truncated OUT line",
        "tag": "A_bj01_sm_slv06_fart",
        "n_ok": len(eqs),
        "n_fart_exit_total": nf,
        "sum_eq": round(sum(eqs), 1),
        "sum_ledger": round(sum(REF.values()), 1),
        "sum_delta": round(sum(deltas), 1),
        "chain": round(x, 1),
        "chain_ledger": round(
            __import__("functools").reduce(lambda a, b: a * b / 500.0, REF.values(), 500.0),
            1,
        ),
        "worst_delta": round(min(deltas), 1),
        "by_lab": by,
        "all_fart_exits": all_hits,
    }
    jp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        "sum",
        summary["sum_eq"],
        "ledger",
        summary["sum_ledger"],
        "d",
        summary["sum_delta"],
        "chain",
        summary["chain"],
        "worst",
        summary["worst_delta"],
        "n_fart",
        nf,
    )
    print("wrote", jp)
    for h in all_hits:
        print(h)
