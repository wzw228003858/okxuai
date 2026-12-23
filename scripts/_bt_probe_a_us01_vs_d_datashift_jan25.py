# -*- coding: utf-8 -*-
"""对账：A 美国日时钟栈 vs D 原栈 + K 线整体前移 12h。

D 侧不改任何 0/1 规则：开仓仍 0/1、日切仍北京 0 点。
只把盘面时间戳 −12h（真北京 12 点的 K 在引擎里变成 0 点）。
两边都关资金费，避免假时钟对不上费率时刻。
月标签：argv[1] 或 BT_LAB（默认 jan25）。
一致 → A 的 day/clock 顺延改全了；不一致 → 还有漏网设置。
"""
from __future__ import annotations

import calendar
import csv
import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ["BT_WORKERS"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from bt_funding import FundingBook  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
LAB = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BT_LAB") or "jan25").strip()
OUT = FLOW / f"F_probe_a_us01_vs_d_datashift_{LAB}.json"
SHIFT_H = 12
FRAC = 0.6


def _month_end(lab: str) -> str:
    _lab, start, _end = ovn._win(lab)
    y, m, _ = (int(x) for x in start.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last:02d}"


class ZeroFunding(FundingBook):
    """资金费时刻跟假时钟对不齐，对账时两边都关掉。"""

    def credit(self, *args, **kwargs) -> float:  # noqa: ANN002, ANN003
        return 0.0


class DataShiftIntraBar(IntraBarResolver):
    """决策钟点 T 读真实 T+shift 的细 K，再把返回行的 ts 写回 T。"""

    def __init__(self, shift_ms: int, **kwargs) -> None:
        super().__init__(**kwargs)
        self._data_shift_ms = int(shift_ms)

    def _shift_rows_back(self, rows):
        if not rows:
            return rows
        s = self._data_shift_ms
        out = []
        for r in rows:
            rr = list(r)
            try:
                rr[0] = str(int(float(rr[0])) - s)
            except Exception:
                pass
            out.append(type(r)(rr) if isinstance(r, tuple) else rr)
        return out

    def _window_rows(self, inst, bar, t0, t1, *, fetch=True):
        s = self._data_shift_ms
        rows = super()._window_rows(
            inst, bar, int(t0) + s, int(t1) + s, fetch=fetch
        )
        return self._shift_rows_back(rows)

    def _hour_rows(self, inst, bar, hour_ts, *, fetch=True):
        s = self._data_shift_ms
        rows = super()._hour_rows(inst, bar, int(hour_ts) + s, fetch=fetch)
        return self._shift_rows_back(rows)


def _base_stack() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["max_slots"] = 6
    ov["bj01_wave_n"] = 3
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["risk_sleeve_frac"] = FRAC
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    ov["vh_exit"] = True
    ov["park4_exit"] = True
    ov["fade3_exit"] = True
    ov["act10_exit"] = True
    ov["wif_exit"] = True
    ov["aave_exit"] = True
    ov["aixbt_exit"] = True
    ov["pnut_exit"] = True
    ov["fart_exit"] = True
    ov["bera_exit"] = True
    ov["cap_exit"] = True
    ov["ct_shape_min_peak"] = 0.002
    ov["ct_shape_min_hold_min"] = 40.0
    ov["soft_peak_mae_thr"] = 0.0
    return ov


def _ov_a_us01() -> dict:
    ov = _base_stack()
    ov["bj01_entry_hours"] = (12, 13)
    ov["bj01_clock_shift_h"] = 12
    ov["bj01_carry_shift_h"] = 0
    ov["bj_day_shift_h"] = 12
    return ov


def _ov_d_plain() -> dict:
    ov = _base_stack()
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["bj01_carry_shift_h"] = 0
    ov["bj_day_shift_h"] = 0
    return ov


def _shift_maps(maps: dict, shift_ms: int) -> dict:
    out: dict = {}
    for inst, m in (maps or {}).items():
        nm: dict = {}
        for ts, row in (m or {}).items():
            nts = int(ts) - int(shift_ms)
            if isinstance(row, (list, tuple)) and row:
                rr = list(row)
                try:
                    # 少数行把 ts 写在 [0]
                    if abs(int(float(rr[0])) - int(ts)) <= 1:
                        rr[0] = nts if not isinstance(rr[0], str) else str(nts)
                except Exception:
                    pass
                nm[nts] = type(row)(rr) if isinstance(row, tuple) else rr
            else:
                nm[nts] = row
        out[inst] = nm
    return out


def _last_eq(tag: str) -> dict:
    p = FLOW / f"F_overnight_{tag}_{LAB}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last, tag
    return {
        "eq": round(float(last["已实现权益"]), 1),
        "dd": round(float(last.get("累计最大回撤%") or 0), 2),
        "end": last.get("日期"),
    }


def _trades(tag: str) -> list[dict]:
    p = FLOW / f"F_trades_{tag}_{LAB}.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def _fp(trades: list[dict], *, hour_shift: int = 0) -> list[tuple]:
    """可比指纹：币/向/出场/pnl；开仓钟点可整体平移。"""
    out = []
    for t in trades:
        eb = str(t.get("entry_bj") or "")
        try:
            h = (int(eb[11:13]) - int(hour_shift)) % 24
            day = eb[:10]
        except Exception:
            h, day = -1, ""
        out.append(
            (
                day,
                h,
                str(t.get("inst") or ""),
                str(t.get("side") or ""),
                str(t.get("reason") or ""),
                round(float(t.get("pnl") or 0), 1),
            )
        )
    return sorted(out)


def _run(tag: str, ov: dict) -> dict:
    for p in (
        FLOW / f"F_overnight_{tag}_{LAB}_daily.csv",
        FLOW / f"F_trades_{tag}_{LAB}.json",
    ):
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    # 注入零资金费：临时替换 FundingBook
    real_fb = a6.FundingBook
    a6.FundingBook = ZeroFunding  # type: ignore[misc, assignment]
    try:
        r = ovn._run_one((tag, "A", LAB, ov, "1m"))
    finally:
        a6.FundingBook = real_fb  # type: ignore[misc, assignment]
    if r.get("error"):
        raise RuntimeError(str(r["error"]))
    le = _last_eq(tag)
    tr = _trades(tag)
    return {
        **le,
        "n_enter": int(r.get("n_enter") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_trades": len(tr),
        "trades": tr,
        "raw": {
            k: r.get(k)
            for k in (
                "equity_end",
                "n_cap_exit",
                "n_shallow_mae",
                "n_vh_exit",
                "n_skip_bj01_h1_h0div",
            )
        },
    }


def main() -> None:
    shift_ms = SHIFT_H * int(ovn.bt.HOUR_MS)
    _lab, start, end = ovn._win(LAB)
    t0, t1 = ovn._ms(start), ovn._ms(end)
    # 多装 12h 真 K，移位后假钟月末仍有持仓路径
    print(
        f"init lab={LAB} shift_h={SHIFT_H} window={start}..{end}",
        flush=True,
    )
    ovn._init(t0, (t1 - ovn.bt.HOUR_MS) + shift_ms)
    maps_real = ovn._WORKER["maps"]
    stamps_month = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t1]
    assert stamps_month, "no stamps"
    ovn._WORKER["stamps_all"] = stamps_month

    # --- arm A: 美国日规则，真 K ---
    tag_a = "A_cmp_us01"
    a_csv = FLOW / f"F_overnight_{tag_a}_{LAB}_daily.csv"
    a_tr = FLOW / f"F_trades_{tag_a}_{LAB}.json"
    if (
        os.environ.get("BT_RESUME", "1") != "0"
        and a_csv.exists()
        and a_tr.exists()
        and _last_eq(tag_a).get("end") == _month_end(LAB)
    ):
        tr = _trades(tag_a)
        le = _last_eq(tag_a)
        a = {
            **le,
            "n_enter": len(tr),
            "n_sl": sum(1 for t in tr if t.get("reason") == "sl"),
            "n_trail": sum(1 for t in tr if t.get("reason") == "trail"),
            "n_trades": len(tr),
            "trades": tr,
            "raw": {},
        }
        print(
            f"KEEP A_us01 eq={a['eq']}({a['dd']}) trades={a['n_trades']}",
            flush=True,
        )
    else:
        ib_plain = IntraBarResolver(
            offline=False,
            keep_from_ms=t0 - ovn.bt.DAY_MS,
            keep_to_ms=t1 + ovn.bt.HOUR_MS,
            http_workers=2,
        )
        ib_plain.drop_cache_daily = False
        ovn._WORKER["maps"] = maps_real
        ovn._WORKER["intrabar"] = ib_plain
        print("RUN A_us01 (rules 12/13 + day_shift=12, real candles)", flush=True)
        a = _run(tag_a, _ov_a_us01())
        print(
            f"  A eq={a['eq']}({a['dd']}) ent={a['n_enter']} trades={a['n_trades']}",
            flush=True,
        )

    # --- arm D: 原 0/1 规则，K 线 −12h ---
    maps_shift = _shift_maps(maps_real, shift_ms)
    ib_shift = DataShiftIntraBar(
        shift_ms,
        offline=False,
        keep_from_ms=t0 - ovn.bt.DAY_MS,
        keep_to_ms=t1 + shift_ms + ovn.bt.HOUR_MS,
        http_workers=2,
    )
    ib_shift.drop_cache_daily = False
    ovn._WORKER["maps"] = maps_shift
    ovn._WORKER["intrabar"] = ib_shift
    print(
        "RUN D_datashift (rules 0/1 unchanged, candles -12h)",
        flush=True,
    )
    d = _run("A_cmp_ddshift", _ov_d_plain())
    print(
        f"  D eq={d['eq']}({d['dd']}) ent={d['n_enter']} trades={d['n_trades']}",
        flush=True,
    )

    # A 的开仓钟点 −12 后应与 D 假钟对齐
    fp_a = _fp(a["trades"], hour_shift=12)
    fp_d = _fp(d["trades"], hour_shift=0)
    set_a, set_d = set(fp_a), set(fp_d)
    only_a = sorted(set_a - set_d)[:20]
    only_d = sorted(set_d - set_a)[:20]
    n_match = len(set_a & set_d)
    summary = {
        "note": (
            f"{LAB} 对账：A 美国日规则 vs D 原规则+K线-12h；两边资金费=0。"
            "指纹=日/开仓小时(A已-12)/币/向/reason/pnl。"
        ),
        "lab": LAB,
        "shift_h": SHIFT_H,
        "a": {
            "tag": "A_cmp_us01",
            "eq": a["eq"],
            "dd": a["dd"],
            "n_enter": a["n_enter"],
            "n_trades": a["n_trades"],
            "raw": a["raw"],
        },
        "d_datashift": {
            "tag": "A_cmp_ddshift",
            "eq": d["eq"],
            "dd": d["dd"],
            "n_enter": d["n_enter"],
            "n_trades": d["n_trades"],
            "raw": d["raw"],
        },
        "eq_delta": round(float(a["eq"]) - float(d["eq"]), 1),
        "n_enter_delta": int(a["n_enter"]) - int(d["n_enter"]),
        "fingerprint_match": n_match,
        "fingerprint_only_a_n": len(set_a - set_d),
        "fingerprint_only_d_n": len(set_d - set_a),
        "fingerprint_only_a_head": only_a,
        "fingerprint_only_d_head": only_d,
        "verdict": (
            "MATCH"
            if abs(float(a["eq"]) - float(d["eq"])) < 0.15
            and int(a["n_enter"]) == int(d["n_enter"])
            and not (set_a - set_d)
            and not (set_d - set_a)
            else "MISMATCH"
        ),
    }
    # 去掉大 trades 再落盘
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"OUT {OUT} verdict={summary['verdict']} "
        f"eq_d={summary['eq_delta']} ent_d={summary['n_enter_delta']} "
        f"fp_match={n_match} only_a={summary['fingerprint_only_a_n']} "
        f"only_d={summary['fingerprint_only_d_n']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
