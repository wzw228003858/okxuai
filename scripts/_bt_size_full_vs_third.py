#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对比：单腿吃满当次预算 vs 始终按 top_n=3 只吃 1/3。

现网: margin = session_budget / len(grp)   → 1腿=全预算
对照: margin = session_budget / TOP_N      → 1腿=1/3 预算（未开的份额不占用 day_used）
规则其余与现网一致: deny opt · 5x · SL10% · cool≥40% · H00÷2 H01÷1 · 近1年
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_DIR = ROOT / "runs" / "bt_flows"
OUT_TXT = OUT_DIR / "size_full_vs_third_1y.txt"
OUT_JSON = OUT_DIR / "size_full_vs_third_1y.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005
COOL = 0.40
TOP_N = 3
MIN_BARS = 200
DAYS = 365


def _session_budget(base_eq: float, hour: int, day: str, day_used: dict[str, float]) -> float:
    n_win = 2 if int(hour) == 0 else 1
    budget = max(0.0, float(base_eq) * FRAC) / float(n_win)
    if int(hour) == 1:
        leftover = max(0.0, float(base_eq) * FRAC - float(day_used.get(day) or 0.0))
        budget = min(budget, leftover)
    return budget


def simulate(
    legs: list,
    *,
    t0: int,
    t1: int,
    deny: set[str],
    compound: bool,
    size_mode: str,
) -> dict:
    """size_mode: by_n_pick | always_topn"""
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in deny]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    day_used: dict[str, float] = {}
    n_tr = n_sk = 0
    blew = False
    n_by_len = {1: 0, 2: 0, 3: 0}
    margin_sum = 0.0
    pnl_sum = 0.0

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if compound and eq < 50:
            blew = True
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        n_pick = len(grp)
        n_by_len[n_pick] = n_by_len.get(n_pick, 0) + 1

        if past5 is not None and past5 >= COOL:
            n_sk += 1
            continue

        n_tr += 1
        base_eq = eq if compound else EQ0
        session_budget = _session_budget(base_eq, hour, day, day_used)
        if size_mode == "always_topn":
            margin = session_budget / float(TOP_N)
            used = margin * n_pick
        else:
            # live: by actual picks
            margin = session_budget / max(n_pick, 1)
            used = session_budget
        notional = margin * LEVER
        pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
        day_used[day] = float(day_used.get(day) or 0.0) + used
        margin_sum += used
        pnl_sum += pnl
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if compound and eq <= 0:
            blew = True
            eq = 0.0
            break

    return {
        "mode": size_mode,
        "compound": compound,
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq / EQ0 - 1) * 100, 2) if EQ0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "n_tr": n_tr,
        "n_sk": n_sk,
        "n_legs": len(wlegs),
        "sess_n1": n_by_len.get(1, 0),
        "sess_n2": n_by_len.get(2, 0),
        "sess_n3": n_by_len.get(3, 0),
        "margin_sum": round(margin_sum, 2),
        "pnl_sum": round(pnl_sum, 2),
        "blew": blew,
    }


def main() -> int:
    deny = set(
        json.loads((ROOT / "runs" / "universe_wf_deny.json").read_text(encoding="utf-8"))[
            "instruments"
        ]
    )
    uni = [
        x["instId"]
        for x in json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8"))[
            "instruments"
        ]
    ]
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    print(f"panel={len(panel)} deny={len(deny)}", flush=True)

    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, TOP_N, la.GATES))
    print(f"legs={len(legs)}", flush=True)

    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    rows = []
    for compound in (False, True):
        for mode in ("by_n_pick", "always_topn"):
            r = simulate(
                legs, t0=t0, t1=t1, deny=deny, compound=compound, size_mode=mode
            )
            rows.append(r)
            tag = "compound" if compound else "fixed"
            label = "满预算/腿数" if mode == "by_n_pick" else "始终÷3"
            print(
                f"{tag:<8} {label:<10} end={r['equity_end']:>10.2f} pnl={r['pnl']:>+10.2f} "
                f"ret={r['ret_pct']:>+7.1f}% DD={r['dd']:6.2f}% "
                f"marginΣ={r['margin_sum']:>10.1f} "
                f"sess1/2/3={r['sess_n1']}/{r['sess_n2']}/{r['sess_n3']}",
                flush=True,
            )

    def fmt(r: dict) -> str:
        tag = "compound" if r["compound"] else "fixed"
        label = "满预算÷腿数(现网)" if r["mode"] == "by_n_pick" else "始终÷3(单腿1/3)"
        return (
            f"{tag:<8} {label:<18} end={r['equity_end']:>10.2f} pnl={r['pnl']:>+10.2f} "
            f"ret={r['ret_pct']:>+7.1f}% DD={r['dd']:6.2f}% min={r['min_eq']:8.2f} "
            f"tr={r['n_tr']:3d} sk={r['n_sk']:3d} marginΣ={r['margin_sum']:10.1f} "
            f"sess_legs1/2/3={r['sess_n1']}/{r['sess_n2']}/{r['sess_n3']} blew={r['blew']}"
        )

    lines = [
        "单腿吃满预算 vs 始终÷3 · 近1年",
        f"窗口 {d0} → {d1}  seed={EQ0}  5x SL10% cool≥40% deny_skip H00÷2 H01÷1",
        "满预算÷腿数: margin=session_budget/n_pick（1腿=100%当次预算）",
        "始终÷3:       margin=session_budget/3（1腿=33%；未用份额留给同日H01）",
        "",
        *[fmt(r) for r in rows],
    ]
    # delta fixed
    fix_full = next(r for r in rows if not r["compound"] and r["mode"] == "by_n_pick")
    fix_third = next(r for r in rows if not r["compound"] and r["mode"] == "always_topn")
    lines += [
        "",
        f"fixed 差额(满预算 - ÷3): pnl={fix_full['pnl'] - fix_third['pnl']:+.2f} "
        f"ret={fix_full['ret_pct'] - fix_third['ret_pct']:+.1f}pp "
        f"DD差={fix_full['dd'] - fix_third['dd']:+.2f}pp",
    ]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines) + "\n"
    OUT_TXT.write_text(text, encoding="utf-8")
    OUT_JSON.write_text(json.dumps({"window": [d0, d1], "rows": rows}, indent=2), encoding="utf-8")
    # Avoid Windows console GBK crash on special dashes
    sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
