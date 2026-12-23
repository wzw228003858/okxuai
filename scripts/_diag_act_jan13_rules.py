# -*- coding: utf-8 -*-
"""ACT 2025-01-13 00:00：现基线规则怎么把它选进来，又怎么 SL。"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
from _bt_probe_bj01_fade3_exit_monthly_jan25_sep26 import _ov  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_act_jan13_rules.json"
INST = "ACT-USDT-SWAP"
HOUR = ovn._ms("2025-01-13")


def _open_ret(maps, inst: str, hour_ts: int, n: int):
    m = maps.get(inst) or {}
    a = m.get(int(hour_ts))
    b = m.get(int(hour_ts) - n * ovn.bt.HOUR_MS)
    if not a or not b:
        return None
    try:
        o0, o1 = float(a[1]), float(b[1])
    except Exception:
        return None
    if o0 <= 0 or o1 <= 0:
        return None
    return o0 / o1 - 1.0


def main() -> None:
    # Need enough history before 1/13 for board/vol/swing
    keep = HOUR - 3 * ovn.bt.DAY_MS
    last = HOUR + 15 * ovn.bt.HOUR_MS
    ovn._init(keep, last)
    maps = ovn._WORKER["maps"]
    ib = ovn._WORKER["intrabar"]
    stamps = [t for t in ovn._WORKER["stamps_all"] if HOUR <= t <= HOUR + 14 * ovn.bt.HOUR_MS]
    assert stamps, "no stamps"

    ov = _ov()
    ov["keep_trades"] = True
    ov["bj01_log_picks"] = True
    ov["stop_at_min_eq"] = False
    ov["eod_flat"] = False
    ov_clean = {
        k: v
        for k, v in ov.items()
        if k not in {"force_entry_short", "_majors_1m", "_majors_fine"}
    }
    soft = float(ov_clean.get("day_flow_btc_thr") or 0.01)
    sl_v = 0.10
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=a6.PAST5_COOL_OFF,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + ovn.bt.HOUR_MS,
        tp=a6.NO_FIXED_TP_PCT,
        sl=sl_v,
        lever=float(ovn.LEVER),
        max_slots=6,
        max_hold_h=a6.MAX_HOLD_DISABLED_H,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=ovn.EQ0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=False,
        board_rank_h=6,
        day_flow_mode="off",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=0.10,
        stop_at_min_eq=False,
        eod_flat=False,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(ovn.LEVER),
        allow_mid_refill=False,
        flat_loss_bj_open=False,
        majors_ref="both",
        majors_maps={"BTC-USDT-SWAP": {}, "ETH-USDT-SWAP": {}, "SOL-USDT-SWAP": {}},
        majors_maps_bar_ms=60_000,
        daily_path=str(FLOW / "F_diag_act_jan13_daily.csv"),
        daily_print_tag="ACT",
        keep_trades=True,
        bj01_log_picks=True,
    )
    kw.update(ov_clean)
    if "min_abs_ret" in kw:
        ovn.bt.GATES["min_abs_ret"] = float(kw.pop("min_abs_ret"))
    if "max_abs_ret" in kw:
        ovn.bt.GATES["max_abs_ret"] = float(kw.pop("max_abs_ret"))
    r = a6.simulate_6slot(**kw)

    wave = None
    for row in r.get("bj01_pick_log") or []:
        if int(row.get("bj_h") or -1) == 0 and str(row.get("day")) == "2025-01-13":
            wave = row
            break

    m1 = maps.get(INST) or {}
    row0 = m1.get(HOUR)
    o0 = float(row0[1]) if row0 else 0.0
    vol24 = 0.0
    for k in range(1, 25):
        rk = m1.get(HOUR - k * ovn.bt.HOUR_MS)
        if not rk:
            continue
        try:
            vol24 += float(rk[7] if len(rk) > 7 else rk[5] or 0)
        except Exception:
            pass
    lows = []
    highs = []
    for k in range(1, 7):
        rk = m1.get(HOUR - k * ovn.bt.HOUR_MS)
        if not rk:
            continue
        try:
            highs.append(float(rk[2]))
            lows.append(float(rk[3]))
        except Exception:
            pass
    lo = min(lows) if lows else 0.0
    hi = max(highs) if highs else 0.0
    prior_swing_long = (o0 / lo - 1.0) if lo > 0 and o0 > 0 else None

    # 1H path after entry
    path = []
    for ts in range(HOUR, HOUR + 14 * ovn.bt.HOUR_MS, ovn.bt.HOUR_MS):
        row = m1.get(ts)
        if not row:
            continue
        o, h, l, c = map(float, (row[1], row[2], row[3], row[4]))
        path.append(
            {
                "bj": datetime.fromtimestamp(ts / 1000, tz=ovn.BJ).strftime("%m-%d %H:%M"),
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "low_vs_entry": round(l / 0.27715155 - 1, 4) if o0 else None,
            }
        )

    trades = [
        t
        for t in (r.get("trades") or [])
        if INST in str(t.get("inst"))
    ]
    if not trades:
        tp = FLOW / "F_trades_A_bj01_sm_slv06_fade3_diag_jan25.json"
        if tp.exists():
            trades = [
                t
                for t in json.loads(tp.read_text(encoding="utf-8"))
                if INST in str(t.get("inst"))
                and str(t.get("entry_bj") or "").startswith("2025-01-13 00")
            ]

    pre = list((wave or {}).get("pre") or [])
    post = list((wave or {}).get("post") or [])
    act_pre = next((x for x in pre if INST in str(x.get("inst"))), None)
    act_post = next((x for x in post if INST in str(x.get("inst"))), None)
    pre_rank = next((i + 1 for i, x in enumerate(pre) if INST in str(x.get("inst"))), None)
    post_rank = next((i + 1 for i, x in enumerate(post) if INST in str(x.get("inst"))), None)

    out = {
        "note": "现基线 fade3 栈；0 点波 ACT 多 → 13:49 SL",
        "features": {
            "open6h": _open_ret(maps, INST, HOUR, 6),
            "turn_1h": _open_ret(maps, INST, HOUR, 1),
            "open24h": _open_ret(maps, INST, HOUR, 24),
            "vol24_quote": vol24,
            "hour_open": o0,
            "prior6h_low": lo,
            "prior6h_high": hi,
            "prior_swing_from_low": prior_swing_long,
            "dd6_long_thr": 0.08,
        },
        "wave": {
            "day": (wave or {}).get("day"),
            "bj_h": (wave or {}).get("bj_h"),
            "dominate": (wave or {}).get("dominate"),
            "n_cap": (wave or {}).get("n_cap"),
            "thin_mode": (wave or {}).get("thin_mode"),
            "bugs": (wave or {}).get("bugs"),
            "pre": pre,
            "post": post,
            "ACT_pre": act_pre,
            "ACT_post": act_post,
            "ACT_pre_rank": pre_rank,
            "ACT_post_rank": post_rank,
        },
        "same_wave_others": [
            t
            for t in (r.get("trades") or [])
            if str(t.get("entry_bj") or "").startswith("2025-01-13 00")
        ],
        "ACT_trade": trades[0] if trades else None,
        "path_1h": path,
        "how_rules_found_it": [
            "流动性 Top250（过去24h 1H quote-vol）→ 进宇宙",
            "open/open-6h ≥ +2% → 进涨幅池",
            "近1H open 已转涨（turn>0）",
            "窗内低点抬到现开 ≥2%（prior swing 曾砸再拉）",
            "多侧 6h 不利位移 <8%（dd6L）",
            "多空 dominate：涨榜振幅和明显大于跌榜 → 定边 long",
            "mild_thin 未踢掉 ACT；blag 未顺延",
            "本波 n_cap=3，ACT 进最终 picks 并开多",
            "出场：1m 门控碰到约 −10% SL（exit_slip 后约 −10.1%）",
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    print(f"OUT {OUT}", flush=True)


if __name__ == "__main__":
    main()
