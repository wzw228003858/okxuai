#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F_sl10 ADX动态切换 + 每日重置冷却CD
=====================================
策略逻辑：
  每日08:20(BJ)用BTC前一交易日收盘日K数据，计算ADX14/DI/MA20：
    ADX >= 25 且 -DI > +DI 且 收盘价 < MA20 → 强熊模式: 5x杠杆, 18h持仓
    其他 → 震荡模式(方案B): 2.5x杠杆, 8h持仓

基础参数：
  - 跌幅榜Top5做空
  - TP 3% / SL 10%
  - 8 slot
  - SL 冷却 1h
  - 连亏3单停开12h
  - 日熔断 17%
  - ★ 每日00:00(BJ)重置所有冷却CD（SL冷却/连亏计数/tp_burst冷却）
    持仓不平仓，跨日延续

用法: python fsl10_adx_switch_daily_reset.py <start> <end> [eq0] [adx_thresh]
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
import retest_live_6slot_anytime as a6
from bt_intrabar import IntraBarResolver

DAY_MS = bt.DAY_MS
HOUR_MS = bt.HOUR_MS

# ===== 强熊模式参数 =====
BEAR_LEVER = 5.0
BEAR_MAX_HOLD_H = 18

# ===== 震荡模式(方案B)参数 =====
NEUTRAL_LEVER = 2.5
NEUTRAL_MAX_HOLD_H = 8

# ===== 公共参数 =====
TP = 0.03
SL = 0.10
MAX_SLOTS = 8
SL_COOL_H = 1.0
CONSEC_SL_CAP = 3
CONSEC_SL_COOL_H = 12.0
DAILY_LOSS_FRAC = 0.17
BOARD_RANK_H = 24
DAILY_RESET_COOL = True


def day_bounds(day, day_end=None):
    d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    d1 = datetime.strptime(day_end or day, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(days=1)
    return int(d0.timestamp() * 1000), int(d1.timestamp() * 1000)


def calc_daily_regimes(maps, t_lo, t_hi, adx_thresh=25):
    """计算每日BTC regime（无前视：用前一天数据判定当天）
    强熊条件：ADX >= thresh 且 -DI > +DI 且 收盘价 < MA20
    """
    btc = maps.get("BTC-USDT-SWAP")
    if not btc:
        btc = next(iter(maps.values()))
    
    t_start = t_lo - 70 * DAY_MS
    daily = {}
    for ts in sorted(btc.keys()):
        if ts < t_start or ts >= t_hi + DAY_MS:
            continue
        dt = datetime.fromtimestamp(int(ts) / 1000, BJ)
        date_str = dt.strftime("%Y-%m-%d")
        o, h, l, c = [float(x) for x in btc[ts][1:5]]
        if date_str not in daily:
            daily[date_str] = [o, h, l, c]
        else:
            k = daily[date_str]
            k[1] = max(k[1], h)
            k[2] = min(k[2], l)
            k[3] = c
    
    dates = sorted(daily.keys())
    n = len(dates)
    
    trs, plus_dms, minus_dms = [], [], []
    for i in range(n):
        o, h, l, c = daily[dates[i]]
        if i == 0:
            trs.append(h - l)
            plus_dms.append(0.0)
            minus_dms.append(0.0)
        else:
            _, ph, pl, pc = daily[dates[i-1]]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)
            up = h - ph
            down = pl - l
            if up > down and up > 0:
                plus_dms.append(up)
                minus_dms.append(0.0)
            elif down > up and down > 0:
                plus_dms.append(0.0)
                minus_dms.append(down)
            else:
                plus_dms.append(0.0)
                minus_dms.append(0.0)
    
    period = 14
    def wilder_smooth(vals, p):
        if len(vals) < p:
            return [None] * len(vals)
        result = [None] * (p - 1)
        s = sum(vals[:p])
        result.append(s)
        for i in range(p, len(vals)):
            s = s - s / p + vals[i]
            result.append(s)
        return result
    
    tr_s = wilder_smooth(trs, period)
    plus_dm_s = wilder_smooth(plus_dms, period)
    minus_dm_s = wilder_smooth(minus_dms, period)
    
    plus_di, minus_di = [], []
    for i in range(n):
        if tr_s[i] is None or tr_s[i] == 0:
            plus_di.append(None)
            minus_di.append(None)
        else:
            plus_di.append(100 * plus_dm_s[i] / tr_s[i])
            minus_di.append(100 * minus_dm_s[i] / tr_s[i])
    
    dx = []
    for i in range(n):
        if plus_di[i] is None:
            dx.append(0.0)
        else:
            s = plus_di[i] + minus_di[i]
            dx.append(100 * abs(plus_di[i] - minus_di[i]) / max(s, 1e-9))
    
    adx = wilder_smooth(dx, period)
    
    closes = [daily[d][3] for d in dates]
    ma20 = [None] * n
    for i in range(19, n):
        ma20[i] = sum(closes[i-19:i+1]) / 20
    
    regimes = {}
    for i, date_str in enumerate(dates):
        if i == 0:
            regimes[date_str] = "neutral"
            continue
        a = adx[i-1]
        pdi = plus_di[i-1]
        mdi = minus_di[i-1]
        m = ma20[i-1]
        c = closes[i-1]
        
        if a is not None and pdi is not None and mdi is not None and m is not None:
            if a >= adx_thresh and mdi > pdi and c < m:
                regimes[date_str] = "strong_bear"
            else:
                regimes[date_str] = "neutral"
        else:
            regimes[date_str] = "neutral"
    
    return regimes


def ts_to_day(ts_ms):
    return datetime.fromtimestamp(ts_ms / 1000, BJ).strftime("%Y-%m-%d")


def main():
    if len(sys.argv) < 3:
        print("用法: python fsl10_adx_switch_daily_reset.py <start> <end> [eq0] [adx_thresh]")
        return 1

    start = sys.argv[1]
    end = sys.argv[2]
    eq0 = float(sys.argv[3]) if len(sys.argv) > 3 else 500.0
    adx_thresh = float(sys.argv[4]) if len(sys.argv) > 4 else 25.0

    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30

    t_lo, t_hi = day_bounds(start, end)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t_lo - 70 * DAY_MS, t_hi)
    stamps = ob._all_hour_stamps(maps)

    regimes = calc_daily_regimes(maps, t_lo, t_hi, adx_thresh)

    def lever_cb(ts):
        day = ts_to_day(int(ts))
        return BEAR_LEVER if regimes.get(day) == "strong_bear" else NEUTRAL_LEVER

    def max_hold_cb(ts):
        day = ts_to_day(int(ts))
        return BEAR_MAX_HOLD_H if regimes.get(day) == "strong_bear" else NEUTRAL_MAX_HOLD_H

    t_start_str = datetime.fromtimestamp(t_lo / 1000, BJ).strftime("%Y-%m-%d")
    t_end_str = datetime.fromtimestamp((t_hi - 1) / 1000, BJ).strftime("%Y-%m-%d")
    strong_bear_days = sum(1 for d, r in regimes.items() if t_start_str <= d <= t_end_str and r == "strong_bear")
    total_days = sum(1 for d in regimes if t_start_str <= d <= t_end_str)
    print(f"F_sl10 ADX动态切换 + 每日重置CD  {start}->{end}", flush=True)
    print(f"ADX阈值={adx_thresh}, eq0={eq0}", flush=True)
    print(f"强熊模式: {BEAR_LEVER}x / {BEAR_MAX_HOLD_H}h  震荡模式: {NEUTRAL_LEVER}x / {NEUTRAL_MAX_HOLD_H}h", flush=True)
    print(f"区间: {t_start_str} ~ {t_end_str}", flush=True)
    print(f"总天数: {total_days}, 强熊日: {strong_bear_days}, 震荡日: {total_days - strong_bear_days}", flush=True)
    print(f"每日00:00重置冷却CD（SL冷却/连亏计数/tp_burst冷却），持仓跨日延续", flush=True)
    print()

    out_dir = ROOT / "runs" / "bt_flows"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / f"fsl10_adx_reset_{start}_{end}.csv"
    out_json = out_dir / f"fsl10_adx_reset_{start}_{end}.json"

    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - DAY_MS, http_workers=1)
    ib.drop_cache_daily = False

    result = a6.simulate_6slot(
        maps, stamps, set(),
        t0=t_lo, t1=t_hi,
        eq0=eq0,
        intrabar=ib,
        daily_path=str(out_csv),
        lever_cb=lever_cb,
        max_hold_cb=max_hold_cb,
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
        print(f"{'日期':12s} {'模式':8s} {'权益(市值)':>10s} {'日收益':>10s} {'回撤':>8s} {'开仓':>4s} {'止盈':>4s} {'止损':>4s}", flush=True)
        print("-" * 80, flush=True)
        for row in daily_rows:
            day_str = row.get('日期', '')
            regime = regimes.get(day_str, 'neutral')
            label = '强熊' if regime == 'strong_bear' else '震荡'
            eq = float(row.get('市值权益', row.get('权益', 0)) or 0)
            ret = float(row.get('日收益率%', 0) or 0)
            dd = float(row.get('最大回撤%', row.get('回撤%', 0)) or 0)
            ent = int(float(row.get('开仓数', row.get('开仓', 0)) or 0))
            tp = int(float(row.get('止盈数', row.get('止盈', 0)) or 0))
            sl = int(float(row.get('止损数', row.get('止损', 0)) or 0))
            print(f"{day_str:12s} {label:8s} {eq:>10.2f} {ret:+10.2f}% {dd:>7.2f}% {ent:>4d} {tp:>4d} {sl:>4d}", flush=True)

    print(f"\n{'='*80}", flush=True)
    print(f"汇总: 收益={ret_pct:+.2f}%  期末={final_eq:.2f}U(已实现)/{mtm_eq:.2f}U(市值)", flush=True)
    print(f"回撤={dd_pct:.2f}%  卡玛={calmar:.2f}", flush=True)
    print(f"模式天数: 强熊={strong_bear_days}天  震荡={total_days - strong_bear_days}天", flush=True)
    print(f"交易统计: 开仓={n_enter}  止盈={n_tp}  止损={n_sl}  超时平={n_maxhold}", flush=True)
    print(f"胜率: {win_rate*100:.1f}%  期末持仓={result.get('n_open_end', 0)}", flush=True)
    print(f"\n日报已保存: {out_csv}", flush=True)

    summary = {
        "strategy": "F_sl10 ADX动态切换 + 每日重置CD",
        "adx_threshold": adx_thresh,
        "bear_lever": BEAR_LEVER,
        "bear_max_hold_h": BEAR_MAX_HOLD_H,
        "neutral_lever": NEUTRAL_LEVER,
        "neutral_max_hold_h": NEUTRAL_MAX_HOLD_H,
        "tp": TP,
        "sl": SL,
        "max_slots": MAX_SLOTS,
        "sl_cool_h": SL_COOL_H,
        "consec_sl_cap": CONSEC_SL_CAP,
        "consec_sl_cool_h": CONSEC_SL_COOL_H,
        "daily_loss_frac": DAILY_LOSS_FRAC,
        "daily_reset_cool": DAILY_RESET_COOL,
        "strong_bear_days": strong_bear_days,
        "neutral_days": total_days - strong_bear_days,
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
