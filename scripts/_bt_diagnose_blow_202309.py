#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断 deny_union 炸毁窗 2023-09-22→2024-09-21。"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT = ROOT / "runs" / "bt_flows" / "diagnose_blow_202309_202409.txt"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200

T0 = int(datetime(2023, 9, 22, tzinfo=BJ).timestamp() * 1000)
T1 = int(datetime(2024, 9, 21, tzinfo=BJ).timestamp() * 1000)


def load_deny() -> set[str]:
    raw = json.loads((ROOT / "runs" / "universe_wf_deny.json").read_text(encoding="utf-8"))
    return set(raw.get("instruments") or [])


def all_universe() -> list[str]:
    items = json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8"))[
        "instruments"
    ]
    return [x["instId"] for x in items]


def main() -> int:
    deny = load_deny()
    panel = {}
    for inst in all_universe():
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
    print(f"panel={len(panel)} deny={len(deny)}", flush=True)
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    legs = [x for x in legs if T0 <= x["ts"] < T1 and x["inst"] not in deny]
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    sessions = []
    coin_pnl: dict[str, float] = defaultdict(float)
    coin_n: Counter = Counter()
    coin_sl: Counter = Counter()

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50:
            break
        items = []
        n_sl = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            items.append((x, ret, reason))
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        bases = [x["inst"].split("-")[0] for x, _, _ in items]
        if past5 is not None and past5 >= COOL:
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "eq": round(eq, 2),
                    "coins": bases,
                    "sl_frac": round(sl_frac, 3),
                    "past5": round(past5, 3),
                }
            )
            continue
        margin = eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        eq_before = eq
        sess_pnl = 0.0
        legs_d = []
        for x, ret, reason in items:
            pnl = notional * ret - notional * FEE * 2
            sess_pnl += pnl
            base = x["inst"].split("-")[0]
            coin_pnl[base] += pnl
            coin_n[base] += 1
            coin_sl[base] += int(reason == "sl")
            legs_d.append(
                {
                    "base": base,
                    "ret": round(ret * 100, 2),
                    "reason": reason,
                    "pnl": round(pnl, 2),
                    "rank": round(float(x.get("rank_ret") or 0) * 100, 2),
                }
            )
        eq += sess_pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "action": "trade",
                "pnl": round(sess_pnl, 2),
                "eq_before": round(eq_before, 2),
                "eq": round(eq, 2),
                "dd": round(max_dd, 2),
                "coins": bases,
                "sl_frac": round(sl_frac, 3),
                "past5": None if past5 is None else round(past5, 3),
                "legs": legs_d,
            }
        )
        if eq <= 0:
            eq = 0.0
            break

    trades = [s for s in sessions if s["action"] == "trade"]
    cools = [s for s in sessions if s["action"] == "cool_skip"]
    losses = sorted([s for s in trades if s["pnl"] < 0], key=lambda x: x["pnl"])
    wins = sorted([s for s in trades if s["pnl"] > 0], key=lambda x: -x["pnl"])

    milestones = []
    for thr in (2000, 1000, 500, 300, 200, 100, 50):
        for s in trades:
            if s["eq"] < thr and (not milestones or milestones[-1][0] != thr):
                # only record first breach of each thr from above peak path
                pass
        hit = next((s for s in trades if s["eq"] < thr), None)
        if hit:
            milestones.append(
                (thr, hit["day"], hit["hour"], hit["eq"], hit["pnl"], hit["coins"])
            )

    by_m: dict[str, float] = defaultdict(float)
    by_m_tr = Counter()
    by_m_sl_legs = Counter()
    by_m_legs = Counter()
    for s in trades:
        m = s["day"][:7]
        by_m[m] += s["pnl"]
        by_m_tr[m] += 1
        for L in s.get("legs") or []:
            by_m_legs[m] += 1
            by_m_sl_legs[m] += int(L["reason"] == "sl")

    # peak date
    peak_s = max(trades, key=lambda x: x.get("eq_before", 0))
    # find absolute peak equity after a trade
    peak_after = max(trades, key=lambda x: x["eq"])

    lines = [
        f"炸毁窗诊断 2023-09-22 → 2024-09-21 (union deny n={len(deny)} 复利 eq0=500)",
        f"trade={len(trades)} cool={len(cools)} end={eq:.2f} min={min_eq:.2f} DD={max_dd:.2f}%",
        f"峰值场后权益: {peak_after['day']} H{peak_after['hour']:02d} eq={peak_after['eq']}",
        "",
        "=== 权益跌破 ===",
    ]
    seen = set()
    for thr, day, hour, e, pnl, coins in milestones:
        if thr in seen:
            continue
        seen.add(thr)
        lines.append(
            f"  <{thr}U @ {day} H{hour:02d} eq={e} sess={pnl:+.2f} coins={','.join(coins)}"
        )

    lines += ["", "=== 月度PnL / SL率 ==="]
    for m in sorted(by_m):
        slr = by_m_sl_legs[m] / max(by_m_legs[m], 1) * 100
        lines.append(
            f"  {m}: pnl={by_m[m]:+8.2f} tr={by_m_tr[m]:3d} "
            f"legs={by_m_legs[m]:3d} sl%={slr:5.1f}%"
        )

    lines += ["", "=== 最差12场 ==="]
    for s in losses[:12]:
        legs = "; ".join(
            f"{L['base']} {L['ret']}%/{L['reason']} {L['pnl']:+.1f}"
            for L in s.get("legs") or []
        )
        lines.append(
            f"  {s['day']} H{s['hour']:02d} pnl={s['pnl']:+.2f} "
            f"eq {s['eq_before']}→{s['eq']} past5={s['past5']} | {legs}"
        )

    lines += ["", "=== 最好5场 ==="]
    for s in wins[:5]:
        lines.append(
            f"  {s['day']} H{s['hour']:02d} pnl={s['pnl']:+.2f} "
            f"eq {s['eq_before']}→{s['eq']} coins={','.join(s['coins'])}"
        )

    lines += ["", "=== 亏最多币 Top15 ==="]
    for base, pnl in sorted(coin_pnl.items(), key=lambda x: x[1])[:15]:
        n = coin_n[base]
        sl = coin_sl[base]
        lines.append(
            f"  {base:<12} pnl={pnl:+9.2f} n={n:3d} sl={sl:3d} sl%={sl/n*100:5.1f}%"
        )

    lines += ["", "=== 赚最多币 Top10 ==="]
    for base, pnl in sorted(coin_pnl.items(), key=lambda x: -x[1])[:10]:
        n = coin_n[base]
        lines.append(f"  {base:<12} pnl={pnl:+9.2f} n={n:3d} sl%={coin_sl[base]/n*100:5.1f}%")

    n_legs = sum(coin_n.values())
    n_sl = sum(coin_sl.values())
    lines += [
        "",
        f"总体 legs={n_legs} sl={n_sl} sl%={n_sl/max(n_legs,1)*100:.1f}% "
        f"亏场%={sum(1 for s in trades if s['pnl']<0)/max(len(trades),1)*100:.1f}% "
        f"均场pnl={sum(s['pnl'] for s in trades)/max(len(trades),1):+.2f}",
    ]

    lines += ["", "=== 开局→峰值 附近 ==="]
    # show around peak
    pi = trades.index(peak_after)
    for s in trades[max(0, pi - 3) : pi + 8]:
        lines.append(
            f"  {s['day']} H{s['hour']:02d} pnl={s['pnl']:+8.2f} eq={s['eq']:9.2f} "
            f"dd={s.get('dd',0):5.1f}% sl={s['sl_frac']} coins={','.join(s['coins'])}"
        )

    lines += ["", "=== 临近打穿前20场 ==="]
    for s in trades[-20:]:
        lines.append(
            f"  {s['day']} H{s['hour']:02d} pnl={s['pnl']:+8.2f} eq={s['eq']:9.2f} "
            f"dd={s.get('dd',0):5.1f}% sl={s['sl_frac']} coins={','.join(s['coins'])}"
        )

    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
