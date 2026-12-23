# -*- coding: utf-8 -*-
"""Diagnose why US 0/1 (BJ 12/13) underperforms BJ 0/1 D baseline."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
MONTHS = (
    "jan25 feb25 mar25 apr25 may25 jun25 jul25 aug25 sep25 "
    "oct25 nov25 dec25 jan26 feb26 mar26 apr26 may26 jun26 "
    "jul26 aug26 sep26"
).split()


def load_trades(tag: str) -> list[dict]:
    rows = []
    for m in MONTHS:
        p = FLOW / f"F_trades_{tag}_{m}.json"
        if not p.exists():
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            t["_lab"] = m
            rows.append(t)
    return rows


def entry_hour(t: dict) -> int:
    eb = str(t.get("entry_bj") or "")
    try:
        return int(eb[11:13])
    except Exception:
        return -1


def summarize(name: str, tr: list[dict]) -> dict:
    by_reason: dict[str, list] = defaultdict(lambda: [0, 0.0])
    by_side: dict[str, list] = defaultdict(lambda: [0, 0.0])
    by_side_reason: dict[str, list] = defaultdict(lambda: [0, 0.0])
    wins = losses = 0
    wp = lp = 0.0
    holds: list[float] = []
    rets: list[float] = []
    for t in tr:
        pnl = float(t.get("pnl") or 0)
        r = str(t.get("reason") or "")
        s = str(t.get("side") or "")
        by_reason[r][0] += 1
        by_reason[r][1] += pnl
        by_side[s][0] += 1
        by_side[s][1] += pnl
        by_side_reason[f"{s}|{r}"][0] += 1
        by_side_reason[f"{s}|{r}"][1] += pnl
        if pnl >= 0:
            wins += 1
            wp += pnl
        else:
            losses += 1
            lp += pnl
        try:
            holds.append(float(t.get("hold_h") or 0))
        except Exception:
            pass
        try:
            rets.append(abs(float(t.get("rank_ret") or 0)))
        except Exception:
            pass
    holds.sort()
    rets.sort()

    def med(a: list[float]) -> float | None:
        if not a:
            return None
        return round(a[len(a) // 2], 4)

    return {
        "name": name,
        "n": len(tr),
        "pnl_sum": round(sum(float(t.get("pnl") or 0) for t in tr), 1),
        "wr": round(wins / max(1, wins + losses), 4),
        "n_win": wins,
        "n_loss": losses,
        "avg_win": round(wp / wins, 2) if wins else None,
        "avg_loss": round(lp / losses, 2) if losses else None,
        "hold_med_h": med(holds),
        "abs_rank_ret_med": med(rets),
        "by_side": {k: {"n": v[0], "pnl": round(v[1], 1)} for k, v in by_side.items()},
        "by_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_reason.items(), key=lambda x: -abs(x[1][1]))
        },
        "top_side_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_side_reason.items(), key=lambda x: x[1][1])[:12]
        },
        "worst_side_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_side_reason.items(), key=lambda x: x[1][1])[:8]
        },
        "best_side_reason": {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(by_side_reason.items(), key=lambda x: -x[1][1])[:8]
        },
    }


def main() -> None:
    us = load_trades("A_dstack_us01")
    d = load_trades("A_bj01_sm_slv06_cap")
    probe = json.loads(
        (FLOW / "F_probe_bj01_h1213_jan25_sep26.json").read_text(encoding="utf-8")
    )
    su = summarize("US_BJ12_13", us)
    sd = summarize("D_BJ0_1", d)

    # monthly eq path
    months = []
    for m in MONTHS:
        row = (probe.get("by_lab") or {}).get(m) or {}
        if "eq" not in row:
            continue
        months.append(
            {
                "lab": m,
                "us_eq": row["eq"],
                "d_eq": row.get("ledger_eq"),
                "delta": row.get("delta"),
                "us_ent": row.get("n_enter"),
                "us_sl": row.get("n_sl"),
                "us_trail": row.get("n_trail"),
            }
        )

    # hours check
    uh = defaultdict(int)
    for t in us:
        uh[entry_hour(t)] += 1
    dh = defaultdict(int)
    for t in d:
        dh[entry_hour(t)] += 1

    # long SL / short SL focus
    def side_reason_pnl(tr, side, reason):
        xs = [
            float(t.get("pnl") or 0)
            for t in tr
            if str(t.get("side")) == side and str(t.get("reason")) == reason
        ]
        return {
            "n": len(xs),
            "pnl": round(sum(xs), 1),
            "avg": round(sum(xs) / len(xs), 2) if xs else None,
        }

    out = {
        "window_sum": {
            "us": probe.get("sum_eq"),
            "d": probe.get("sum_ledger"),
            "delta": probe.get("sum_delta"),
            "chain_us": probe.get("chain"),
            "chain_d": probe.get("chain_ledger"),
        },
        "entry_hours_us": dict(sorted(uh.items())),
        "entry_hours_d": dict(sorted(dh.items())),
        "us": su,
        "d": sd,
        "delta_trade_pnl": round(su["pnl_sum"] - sd["pnl_sum"], 1),
        "long_sl": {
            "us": side_reason_pnl(us, "long", "sl"),
            "d": side_reason_pnl(d, "long", "sl"),
        },
        "short_sl": {
            "us": side_reason_pnl(us, "short", "sl"),
            "d": side_reason_pnl(d, "short", "sl"),
        },
        "long_trail": {
            "us": side_reason_pnl(us, "long", "trail"),
            "d": side_reason_pnl(d, "long", "trail"),
        },
        "short_trail": {
            "us": side_reason_pnl(us, "short", "trail"),
            "d": side_reason_pnl(d, "short", "trail"),
        },
        "long_div": {
            "us": side_reason_pnl(us, "long", "div_exit"),
            "d": side_reason_pnl(d, "long", "div_exit"),
        },
        "long_shallow": {
            "us": side_reason_pnl(us, "long", "shallow_mae"),
            "d": side_reason_pnl(d, "long", "shallow_mae"),
        },
        "months_worst_delta": sorted(months, key=lambda x: float(x.get("delta") or 0))[
            :8
        ],
        "months_best_delta": sorted(
            months, key=lambda x: -float(x.get("delta") or 0)
        )[:5],
    }
    path = FLOW / "F_diag_us01_vs_d_why.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OUT {path}", flush=True)
    print(
        "sum US/D/d",
        out["window_sum"],
        "trade_pnl_d",
        out["delta_trade_pnl"],
        flush=True,
    )
    print("US", {k: su[k] for k in ("n", "pnl_sum", "wr", "avg_win", "avg_loss", "hold_med_h", "abs_rank_ret_med", "by_side")}, flush=True)
    print("D ", {k: sd[k] for k in ("n", "pnl_sum", "wr", "avg_win", "avg_loss", "hold_med_h", "abs_rank_ret_med", "by_side")}, flush=True)
    print("long_sl", out["long_sl"], flush=True)
    print("short_sl", out["short_sl"], flush=True)
    print("long_trail", out["long_trail"], flush=True)
    print("short_trail", out["short_trail"], flush=True)
    print("long_div", out["long_div"], flush=True)
    print("long_shallow", out["long_shallow"], flush=True)
    print("reason_us_top", list(su["by_reason"].items())[:10], flush=True)
    print("reason_d_top", list(sd["by_reason"].items())[:10], flush=True)


if __name__ == "__main__":
    main()
