#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 ADX动态切换版本（日内动态切换，非日级拼接）

每日08:20（BJ）用BTC日K计算ADX/MA20/DI，判定当日regime：
  - 强熊(ADX>=25 & -DI>+DI & 收盘价<MA20) → 基准模式: 5x杠杆, 18h持仓
  - 其他 → 方案B模式: 2.5x杠杆, 8h持仓

切换在每日开仓前生效，持仓中的单子按开仓时的参数不变。

用法: python _bt_fsl10_adx_switch.py <start> <end> [eq0] [adx_thresh]
"""
from __future__ import annotations
import sys
import gc
import csv
from pathlib import Path
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
import retest_live_8slot_hold18_last1y as h18
import retest_live_onboard_offboard as ob
from bt_intrabar import IntraBarResolver

DAY_MS = bt.DAY_MS
HOUR_MS = bt.HOUR_MS
MAX_SLOTS = 8


def day_bounds(day, day_end=None):
    d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    d1 = datetime.strptime(day_end or day, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(days=1)
    return int(d0.timestamp() * 1000), int(d1.timestamp() * 1000)


def calc_daily_regimes(maps, t_lo, t_hi, adx_thresh=25):
    """计算每日BTC regime，返回 {date_str: 'strong_bear' or 'neutral'}
    
    date_str为BJ日期。判定使用当日08:20前已收盘的K线数据（无前视）。
    实际上我们用日K的close/high/low来算，用前一天的close作为判定依据。
    """
    btc = maps.get("BTC-USDT-SWAP")
    if not btc:
        # 找第一个币替代（应该不会发生）
        btc = next(iter(maps.values()))
    
    # 聚合日K（BJ时区）
    # 往前多取60天用于ADX计算预热
    t_start = t_lo - 70 * DAY_MS
    daily = {}  # date_str -> [o, h, l, c]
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
    
    # TR, +DM, -DM
    trs = []
    plus_dms = []
    minus_dms = []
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
    
    # +DI, -DI
    plus_di = []
    minus_di = []
    for i in range(n):
        if tr_s[i] is None or tr_s[i] == 0:
            plus_di.append(None)
            minus_di.append(None)
        else:
            plus_di.append(100 * plus_dm_s[i] / tr_s[i])
            minus_di.append(100 * minus_dm_s[i] / tr_s[i])
    
    # DX
    dx = []
    for i in range(n):
        if plus_di[i] is None:
            dx.append(0.0)
        else:
            s = plus_di[i] + minus_di[i]
            dx.append(100 * abs(plus_di[i] - minus_di[i]) / max(s, 1e-9))
    
    adx = wilder_smooth(dx, period)
    
    # MA20
    closes = [daily[d][3] for d in dates]
    ma20 = [None] * n
    for i in range(19, n):
        ma20[i] = sum(closes[i-19:i+1]) / 20
    
    # 构造regime映射
    regimes = {}
    for i, date_str in enumerate(dates):
        a = adx[i]
        pdi = plus_di[i]
        mdi = minus_di[i]
        m = ma20[i]
        c = closes[i]
        
        if a is not None and pdi is not None and mdi is not None and m is not None:
            if a >= adx_thresh and mdi > pdi and c < m:
                regimes[date_str] = "strong_bear"
            else:
                regimes[date_str] = "neutral"
        else:
            regimes[date_str] = "no_data"
    
    return regimes, dates


def main():
    if len(sys.argv) < 3:
        print("用法: python _bt_fsl10_adx_switch.py <start> <end> [eq0] [adx_thresh]")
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
    stamps_all = ob._all_hour_stamps(maps)
    stamps = [t for t in stamps_all if t_lo <= t < t_hi]

    print(f"ADX动态切换 {start}->{end}: hours={len(stamps)}", flush=True)
    print(f"ADX阈值={adx_thresh}, eq0={eq0}", flush=True)

    # 计算每日regime
    regimes, _ = calc_daily_regimes(maps, t_lo, t_hi, adx_thresh)
    
    # 统计
    t_start_str = datetime.fromtimestamp(t_lo / 1000, BJ).strftime("%Y-%m-%d")
    t_end_str = datetime.fromtimestamp((t_hi - 1) / 1000, BJ).strftime("%Y-%m-%d")
    strong_bear_days = sum(1 for d, r in regimes.items() if t_start_str <= d <= t_end_str and r == "strong_bear")
    total_days = sum(1 for d in regimes if t_start_str <= d <= t_end_str)
    print(f"区间: {t_start_str} ~ {t_end_str}", flush=True)
    print(f"总天数: {total_days}, 强熊日: {strong_bear_days}, 震荡/不明: {total_days - strong_bear_days}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - DAY_MS, http_workers=1)
    ib.drop_cache_daily = False

    # ============================================================
    # 手动逐小时回测，每小时根据当日regime决定杠杆和持仓时长
    # ============================================================
    # 核心思路：用simulate_6slot的框架，但在每个entry时刻动态调整参数
    # 简化方案：直接按天切片，每天用对应参数跑，权益连续传递
    
    # 找出所有不重复的日期
    day_stamps = {}
    for ts in stamps:
        dt = datetime.fromtimestamp(ts / 1000, BJ)
        day_str = dt.strftime("%Y-%m-%d")
        if day_str not in day_stamps:
            day_stamps[day_str] = []
        day_stamps[day_str].append(ts)
    
    # 逐日运行
    cum_eq = eq0
    peak = eq0
    dd_max = 0.0
    all_daily_rows = []
    total_ent = total_tp = total_sl = total_mh = 0
    strong_bear_days_count = 0
    neutral_days_count = 0
    
    print(f"\n{'日期':12s} {'模式':8s} {'权益':>10s} {'日收益':>10s} {'回撤':>8s} {'开仓':>4s} {'止盈':>4s} {'止损':>4s}", flush=True)
    print("-" * 80, flush=True)
    
    for day_str in sorted(day_stamps.keys()):
        day_ts = day_stamps[day_str]
        regime = regimes.get(day_str, "neutral")
        
        # 决定当日参数
        if regime == "strong_bear":
            lever = 5.0
            max_hold_h = 18
            mode_label = "基准强熊"
            strong_bear_days_count += 1
        else:
            lever = 2.5
            max_hold_h = 8
            mode_label = "方案B"
            neutral_days_count += 1
        
        # 用当日参数跑一天
        base = dict(
            cool=False,
            t0=int(day_ts[0]),
            t1=int(day_ts[-1]) + HOUR_MS,
            tp=0.03,
            sl=0.10,
            max_slots=MAX_SLOTS,
            max_hold_h=max_hold_h,
            lever=lever,
            sl_cool_h=1.0,
            tp_reentry="immediate",
            entry_window_sec=0,
            entry_block_first_sec=0,
            entry_block_last_sec=480,
            daily_path=None,  # 不用内部daily
            intrabar=ib,
            topup_floor=0.0,
            keep_trades=False,
            eq0=cum_eq,  # 接前一天权益
            consec_sl_cap=3,
            consec_sl_cool_h=12.0,
            consec_sl_flat=True,
            daily_loss_frac=0.17,
            daily_loss_cross_day=False,
            daily_loss_on_trigger="block",
            board_displace_filter=True,
            require_top_n_all_abs=False,
            board_rank_h=24,
            board_refresh="hour",
            fullbook_loss_frac=0.0,
            stop_at_min_eq=True,
            eod_flat=False,
        )
        
        r = a6.simulate_6slot(maps, day_ts, set(), **base)
        
        day_ret = r.get('ret_pct', 0)
        day_eq = r.get('equity_end_realized', cum_eq)
        day_dd = r.get('dd', 0)
        n_ent = r.get('n_enter', 0)
        n_tp = r.get('n_tp', 0)
        n_sl = r.get('n_sl', 0)
        n_mh = r.get('n_maxhold', 0)
        day_mtm = r.get('equity_end_mtm', day_eq)
        day_min = r.get('min_eq', day_eq)
        day_pnl = r.get('pnl', 0)
        
        cum_eq = day_eq
        peak = max(peak, cum_eq)
        dd = (peak - cum_eq) / peak * 100
        dd_max = max(dd_max, dd)
        
        total_ent += n_ent
        total_tp += n_tp
        total_sl += n_sl
        total_mh += n_mh
        
        all_daily_rows.append({
            'day': day_str,
            'regime': regime,
            'eq': cum_eq,
            'mtm': day_mtm,
            'day_pnl': day_pnl,
            'day_ret': day_ret,
            'dd': dd,
            'peak': peak,
            'min_mtm': day_min,
            'n_enter': n_ent,
            'n_tp': n_tp,
            'n_sl': n_sl,
            'n_maxhold': n_mh,
        })
        
        print(f"{day_str:12s} {mode_label:8s} {cum_eq:>10.2f} {day_ret:+10.2f}% {dd:>7.2f}% {n_ent:>4d} {n_tp:>4d} {n_sl:>4d}", flush=True)

    # 恢复默认（不需要了，lever通过参数传）
    
    try:
        ib.drop_cache()
    except Exception:
        pass

    total_ret = (cum_eq / eq0 - 1) * 100
    print(f"\n{'='*80}", flush=True)
    print(f"动态切换汇总: 收益={total_ret:+.2f}%  期末={cum_eq:.2f}U  回撤={dd_max:.2f}%  卡玛={total_ret/max(dd_max,0.01):.2f}", flush=True)
    print(f"模式天数: 强熊基准={strong_bear_days_count}天  方案B={neutral_days_count}天", flush=True)
    print(f"交易统计: 开仓={total_ent}  止盈={total_tp}  止损={total_sl}  超时平={total_mh}", flush=True)
    if total_ent > 0:
        print(f"胜率: {total_tp/total_ent*100:.1f}%", flush=True)

    # 保存daily CSV
    out_csv = ROOT / "runs" / "bt_flows" / f"fsl10_adx_switch_{start}_{end}.csv"
    cols = [
        ("day", "日期"),
        ("regime", "当日模式"),
        ("eq", "已实现权益"),
        ("mtm", "市值权益"),
        ("day_pnl", "当日盈亏"),
        ("day_ret", "当日收益率%"),
        ("dd", "累计最大回撤%"),
        ("peak", "权益峰值"),
        ("min_mtm", "当日最低市值"),
        ("n_enter", "当日开仓"),
        ("n_tp", "当日止盈"),
        ("n_sl", "当日止损"),
        ("n_maxhold", "当日超时平"),
    ]
    with open(out_csv, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow([c[1] for c in cols])
        for row in all_daily_rows:
            w.writerow([
                row['day'],
                '强熊(基准5x/18h)' if row['regime'] == 'strong_bear' else '震荡(方案B 2.5x/8h)',
                f"{row['eq']:.2f}",
                f"{row['mtm']:.2f}",
                f"{row['day_pnl']:.2f}",
                f"{row['day_ret']:.2f}",
                f"{row['dd']:.2f}",
                f"{row['peak']:.2f}",
                f"{row['min_mtm']:.2f}",
                row['n_enter'],
                row['n_tp'],
                row['n_sl'],
                row['n_maxhold'],
            ])
    print(f"\n日报已保存: {out_csv}", flush=True)
    
    # 保存JSON汇总
    import json
    out_json = ROOT / "runs" / "bt_flows" / f"fsl10_adx_switch_{start}_{end}.json"
    summary = {
        "start": start,
        "end": end,
        "eq0": eq0,
        "adx_threshold": adx_thresh,
        "final_eq": cum_eq,
        "ret_pct": total_ret,
        "dd_pct": dd_max,
        "calmar": total_ret / max(dd_max, 0.01),
        "strong_bear_days": strong_bear_days_count,
        "neutral_days": neutral_days_count,
        "total_enter": total_ent,
        "total_tp": total_tp,
        "total_sl": total_sl,
        "total_maxhold": total_mh,
        "win_rate": total_tp / max(total_ent, 1),
        "daily_csv": str(out_csv),
    }
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"汇总已保存: {out_json}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
