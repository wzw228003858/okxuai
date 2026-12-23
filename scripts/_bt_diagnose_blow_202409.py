#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断 deny_skip 随机样本炸毁窗 2024-09-12→2025-09-12。"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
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
OUT = ROOT / "runs" / "bt_flows" / "diagnose_blow_202409_202509.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "diagnose_blow_202409_202509.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200

T0 = int(datetime(2024, 9, 12, tzinfo=BJ).timestamp() * 1000)
T1 = int(datetime(2025, 9, 12, tzinfo=BJ).timestamp() * 1000)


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
    print(f"panel={len(panel)}", flush=True)
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    legs = [x for x in legs if T0 <= x["ts"] < T1 and x["inst"] not in deny]
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    print(f"legs_in_window={len(legs)} sessions={len(by_ts)}", flush=True)

    # compound path with full leg detail until blow
    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    sessions = []
    coin_pnl: dict[str, float] = defaultdict(float)
    coin_n: Counter = Counter()
    coin_sl: Counter = Counter()
    coin_loss: dict[str, float] = defaultdict(float)

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50:
            break
        n_sl = 0
        items = []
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
        leg_detail = []
        for x, ret, reason in items:
            pnl = notional * ret - notional * FEE * 2
            sess_pnl += pnl
            base = x["inst"].split("-")[0]
            coin_pnl[base] += pnl
            coin_n[base] += 1
            coin_sl[base] += int(reason == "sl")
            if pnl < 0:
                coin_loss[base] += pnl
            leg_detail.append(
                {
                    "base": base,
                    "rank_ret": round(float(x.get("rank_ret") or 0) * 100, 2),
                    "ret": round(ret * 100, 2),
                    "reason": reason,
                    "pnl": round(pnl, 2),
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
                "legs": leg_detail,
            }
        )
        if eq <= 0:
            eq = 0.0
            break

    trades = [s for s in sessions if s["action"] == "trade"]
    cools = [s for s in sessions if s["action"] == "cool_skip"]
    losses = sorted([s for s in trades if s["pnl"] < 0], key=lambda x: x["pnl"])
    wins = sorted([s for s in trades if s["pnl"] > 0], key=lambda x: -x["pnl"])

    # find when equity first fell below key levels
    milestones = []
    for thr in (400, 300, 200, 100, 50):
        for s in trades:
            if s["eq"] < thr:
                milestones.append((thr, s["day"], s["hour"], s["eq"], s["pnl"], s["coins"]))
                break

    # monthly pnl
    by_m: dict[str, float] = defaultdict(float)
    by_m_tr: Counter = Counter()
    for s in trades:
        m = s["day"][:7]
        by_m[m] += s["pnl"]
        by_m_tr[m] += 1

    # worst consecutive drawdown stretch: from peak session to trough
    peak_eq = EQ0
    peak_i = -1
    worst = None
    for i, s in enumerate(trades):
        if s.get("eq_before", s["eq"]) >= peak_eq:
            peak_eq = s.get("eq_before", s["eq"])
            peak_i = i
        dd = (peak_eq - s["eq"]) / peak_eq * 100 if peak_eq else 0
        if worst is None or dd > worst[0]:
            worst = (dd, peak_i, i, peak_eq, s["eq"], trades[peak_i]["day"] if peak_i >= 0 else "?", s["day"])

    lines = [
        "炸毁窗诊断 2024-09-12 → 2025-09-12 (deny_skip 复利 eq0=500)",
        f"sessions_trade={len(trades)} cool_skip={len(cools)} end_eq={eq:.2f} "
        f"min_eq={min_eq:.2f} max_dd={max_dd:.2f}%",
        "",
        "=== 权益跌破关键点 ===",
    ]
    for thr, day, hour, e, pnl, coins in milestones:
        lines.append(f"  <{thr}U @ {day} H{hour:02d} eq={e} sess_pnl={pnl:+.2f} coins={','.join(coins)}")

    lines += ["", "=== 月度复利PnL ==="]
    for m in sorted(by_m):
        lines.append(f"  {m}: pnl={by_m[m]:+.2f} trades={by_m_tr[m]}")

    lines += ["", "=== 最差10场（按session pnl）==="]
    for s in losses[:10]:
        legs = "; ".join(
            f"{L['base']} ret={L['ret']}%/{L['reason']} pnl={L['pnl']:+.1f}"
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

    lines += ["", "=== 币种归因（亏损最多 Top15）==="]
    worst_coins = sorted(coin_pnl.items(), key=lambda x: x[1])[:15]
    for base, pnl in worst_coins:
        n = coin_n[base]
        sl = coin_sl[base]
        lines.append(
            f"  {base:<12} pnl={pnl:+8.2f} n={n:3d} sl={sl:3d} "
            f"sl%={sl/n*100:5.1f}% loss_sum={coin_loss[base]:+.2f}"
        )

    lines += ["", "=== 币种归因（盈利最多 Top10）==="]
    for base, pnl in sorted(coin_pnl.items(), key=lambda x: -x[1])[:10]:
        n = coin_n[base]
        lines.append(f"  {base:<12} pnl={pnl:+8.2f} n={n:3d} sl%={coin_sl[base]/n*100:5.1f}%")

    # SL rate overall
    n_sl_legs = sum(coin_sl.values())
    n_legs = sum(coin_n.values())
    lines += [
        "",
        f"总体: legs={n_legs} sl_legs={n_sl_legs} sl_rate={n_sl_legs/max(n_legs,1)*100:.1f}%",
        f"平均每场 pnl={sum(s['pnl'] for s in trades)/max(len(trades),1):+.2f}",
        f"亏损场占比={sum(1 for s in trades if s['pnl']<0)/max(len(trades),1)*100:.1f}%",
    ]
    if worst:
        lines.append(
            f"最大回撤段: {worst[5]} → {worst[6]} peak={worst[3]:.1f} trough={worst[4]:.1f} "
            f"DD={worst[0]:.1f}%"
        )

    # first 20 trades path
    lines += ["", "=== 开局前20个成交场（权益轨迹）==="]
    for s in trades[:20]:
        lines.append(
            f"  {s['day']} H{s['hour']:02d} pnl={s['pnl']:+7.2f} eq={s['eq']:7.2f} "
            f"dd={s.get('dd',0):5.1f}% sl={s['sl_frac']} coins={','.join(s['coins'])}"
        )

    # last 15 before death
    lines += ["", "=== 临近打穿前15个成交场 ==="]
    for s in trades[-15:]:
        lines.append(
            f"  {s['day']} H{s['hour']:02d} pnl={s['pnl']:+7.2f} eq={s['eq']:7.2f} "
            f"dd={s.get('dd',0):5.1f}% sl={s['sl_frac']} coins={','.join(s['coins'])}"
        )

    # compare without deny? optional quick
    report = {
        "end_eq": eq,
        "min_eq": min_eq,
        "max_dd": max_dd,
        "n_trade": len(trades),
        "n_cool": len(cools),
        "milestones": milestones,
        "monthly": {m: round(by_m[m], 2) for m in sorted(by_m)},
        "worst_sessions": losses[:10],
        "worst_coins": [
            {"base": b, "pnl": round(p, 2), "n": coin_n[b], "sl": coin_sl[b]}
            for b, p in worst_coins
        ],
    }
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
