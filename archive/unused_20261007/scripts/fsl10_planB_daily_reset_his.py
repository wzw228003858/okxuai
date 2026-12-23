#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F_sl10 纯方案B + 每日重置冷却CD
===============================
策略参数：
  - 跌幅榜Top5做空
  - TP 3% / SL 10%
  - 2.5x 杠杆
  - 8h 最长持仓
  - 8 slot
  - SL 冷却 1h
  - 连亏3单停开12h
  - 日熔断 17%
  - ★ 每日00:00(BJ)重置所有冷却CD（SL冷却/连亏计数/tp_burst冷却）
    持仓不平仓，跨日延续

每日重置CD效果：
  - 前一天触发的SL冷却、连亏冷却等，过了零点全部清零
  - 实盘可通过代码中每日零点重置计数器实现，不是作弊

用法: python fsl10_planB_daily_reset.py <start> <end> [eq0]
"""
from __future__ import annotations
import sys
import gc
import csv
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt
import retest_live_8slot_hold18_last1y as h18
import retest_live_onboard_offboard as ob
import _vendor_his_6slot_anytime as a6
from bt_intrabar import IntraBarResolver

DAY_MS = bt.DAY_MS
HOUR_MS = bt.HOUR_MS

# ===== 策略参数 =====
LEVER = 2.5           # 杠杆
MAX_HOLD_H = 8        # 最长持仓小时数
TP = 0.03             # 止盈
SL = 0.10             # 止损
MAX_SLOTS = 8         # 最大持仓数
SL_COOL_H = 1.0       # SL冷却小时
CONSEC_SL_CAP = 3     # 连亏停开阈值
CONSEC_SL_COOL_H = 12.0  # 连亏停开时长
DAILY_LOSS_FRAC = 0.17   # 日熔断比例
BOARD_RANK_H = 24     # 跌幅榜回看小时数
DAILY_RESET_COOL = True  # 每日零点重置冷却CD


def day_bounds(day, day_end=None):
    d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    d1 = datetime.strptime(day_end or day, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(days=1)
    return int(d0.timestamp() * 1000), int(d1.timestamp() * 1000)


def main():
    if len(sys.argv) < 3:
        print("用法: python fsl10_planB_daily_reset.py <start> <end> [eq0]")
        return 1

    start = sys.argv[1]
    end = sys.argv[2]
    eq0 = float(sys.argv[3]) if len(sys.argv) > 3 else 500.0

    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30

    t_lo, t_hi = day_bounds(start, end)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t_lo - 3 * DAY_MS, t_hi)
    stamps = ob._all_hour_stamps(maps)

    t_start_str = datetime.fromtimestamp(t_lo / 1000, BJ).strftime("%Y-%m-%d")
    t_end_str = datetime.fromtimestamp((t_hi - 1) / 1000, BJ).strftime("%Y-%m-%d")
    print(f"F_sl10 纯方案B + 每日重置CD  {start}->{end}", flush=True)
    print(f"参数: {LEVER}x杠杆 / {MAX_HOLD_H}h持仓 / TP{TP*100:.0f}% / SL{SL*100:.0f}% / {MAX_SLOTS}slot", flush=True)
    print(f"区间: {t_start_str} ~ {t_end_str}", flush=True)
    print(f"每日00:00重置冷却CD（SL冷却/连亏计数/tp_burst冷却），持仓跨日延续", flush=True)
    print()

    out_dir = ROOT / "runs" / "bt_flows"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / f"fsl10_planB_hiseng_{start}_{end}.csv"
    out_json = out_dir / f"fsl10_planB_hiseng_{start}_{end}.json"

    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - DAY_MS, http_workers=1)
    ib.drop_cache_daily = False

    result = a6.simulate_6slot(
        maps, stamps, set(),
        t0=t_lo, t1=t_hi,
        eq0=eq0,
        intrabar=ib,
        daily_path=str(out_csv),
        lever=LEVER,
        max_hold_h=MAX_HOLD_H,
        daily_reset_cool=DAILY_RESET_COOL,
        tp=TP,
        sl=SL,
        max_slots=MAX_SLOTS,
        sl_cool_h=SL_COOL_H,
        tp_reentry="immediate",
        consec_sl_cap=CONSEC_SL_CAP,
        consec_sl_cool_h=CONSEC_SL_COOL_H,
        daily_loss_frac=DAILY_LOSS_FRAC,
        board_rank_h=BOARD_RANK_H,
        eod_flat=False,
    )

    try:
        ib.drop_cache()
    except Exception:
        pass

    ret_pct = result.get('ret_pct', 0)
    dd_pct = result.get('dd', 0)
    final_eq = result.get('equity_end_realized', 0)
    mtm_eq = result.get('equity_end_mtm', 0)
    calmar = ret_pct / max(dd_pct, 0.01)
    
    n_enter = result.get('n_enter', 0)
    n_tp = result.get('n_tp', 0)
    n_sl = result.get('n_sl', 0)
    n_maxhold = result.get('n_maxhold', 0)
    win_rate = n_tp / max(n_enter, 1)

    # 打印每日
    daily_rows = []
    try:
        with open(out_csv, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            for row in reader:
                daily_rows.append(row)
    except Exception:
        pass

    if daily_rows:
        print(f"{'日期':12s} {'权益(市值)':>10s} {'日收益':>10s} {'回撤':>8s} {'开仓':>4s} {'止盈':>4s} {'止损':>4s}", flush=True)
        print("-" * 70, flush=True)
        for row in daily_rows:
            day_str = row.get('日期', '')
            eq = float(row.get('市值权益', row.get('权益', 0)) or 0)
            ret = float(row.get('日收益率%', 0) or 0)
            dd = float(row.get('最大回撤%', row.get('回撤%', 0)) or 0)
            ent = int(float(row.get('开仓数', row.get('开仓', 0)) or 0))
            tp = int(float(row.get('止盈数', row.get('止盈', 0)) or 0))
            sl = int(float(row.get('止损数', row.get('止损', 0)) or 0))
            print(f"{day_str:12s} {eq:>10.2f} {ret:+10.2f}% {dd:>7.2f}% {ent:>4d} {tp:>4d} {sl:>4d}", flush=True)

    print(f"\n{'='*70}", flush=True)
    print(f"汇总: 收益={ret_pct:+.2f}%  期末={final_eq:.2f}U(已实现)/{mtm_eq:.2f}U(市值)", flush=True)
    print(f"回撤={dd_pct:.2f}%  卡玛={calmar:.2f}", flush=True)
    print(f"交易统计: 开仓={n_enter}  止盈={n_tp}  止损={n_sl}  超时平={n_maxhold}", flush=True)
    print(f"胜率: {win_rate*100:.1f}%  期末持仓={result.get('n_open_end', 0)}", flush=True)
    print(f"\n日报已保存: {out_csv}", flush=True)

    summary = {
        "strategy": "F_sl10 纯方案B + 每日重置CD (his engine)",
        "lever": LEVER,
        "max_hold_h": MAX_HOLD_H,
        "tp": TP,
        "sl": SL,
        "max_slots": MAX_SLOTS,
        "sl_cool_h": SL_COOL_H,
        "consec_sl_cap": CONSEC_SL_CAP,
        "consec_sl_cool_h": CONSEC_SL_COOL_H,
        "daily_loss_frac": DAILY_LOSS_FRAC,
        "daily_reset_cool": DAILY_RESET_COOL,
        "start": start, "end": end, "eq0": eq0,
        "final_eq_realized": final_eq,
        "final_eq_mtm": mtm_eq,
        "ret_pct": ret_pct,
        "dd_pct": dd_pct,
        "calmar": calmar,
        "total_enter": n_enter,
        "total_tp": n_tp,
        "total_sl": n_sl,
        "total_maxhold": n_maxhold,
        "win_rate": win_rate,
        "daily_csv": str(out_csv),
    }
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"汇总已保存: {out_json}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

