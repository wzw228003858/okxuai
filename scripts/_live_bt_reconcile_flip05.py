#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live ↔ BT causal reconcile for flip05 trail / A·C books.

Default (**synced**): start **from now** with **full A/C recommend stack**.
Seed = **current live** equity / opens / peak / cool / UPL; BT runs current
hour → as-of (default **now − 5min**, ``RECON_LAG_SEC``).

``RECON_LAG_SEC`` (default 300): **给对账拉 1H K / 算冻榜留时间**。
BT 终点 = wall−lag；loop 跳过每 BJ 整点后前 ``lag`` 秒，避开 tip 窗与实盘抢带宽。

``RECON_SEED_DAY_OPEN=1``: legacy day-open snap seed + day→asof path.

``--independent``: cold-start day→asof (no live seed_open); still full stack;
eq0 prefers seed_equity (500). Loop ticks **增量续跑**: save ckpt after each
tick, next tick resumes from prior asof (``resume_ms``) with seed opens/eq/cool.

``--loop`` / ``RECON_LOOP_SEC``: warm maps; each tick merges disk tip 1H for
asof hour (HTTP tip if still missing) so freeze_parity does not see bt_n=0.
Independent loop = continue from ``live_bt_reconcile_{book}_ckpt.json`` (BJ day).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_CASCADE", "1m")

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
FLOW = ROOT / "runs" / "bt_flows"
BOOK_REC = {
    "A": "recommend_F_A_a5g05_cs2_mfb10.json",
    "C": "recommend_F_C_t03_a7g15.json",
    "D": "recommend_F_D_bj01_ps60_h1div.json",
    "FLIP05": "recommend_F_flip05_trail.json",
}
# Runtime target (set by main / CLI); default A for live A/C era
REC_NAME = BOOK_REC["A"]
TARGET_ACCOUNT = ""
TARGET_BOOK = "A"
BOOK_IDS = frozenset({"A", "C", "D"})


def _recon_lag_sec() -> float:
    """Seconds to lag BT asof / skip hour-open (default 5 min).

    Purpose: leave time after BJ :00 for 1H open tip + freeze rank (拉 K 算冻榜)
    before reconcile races live or tips a half-formed hour.
    """
    raw = (os.getenv("RECON_LAG_SEC") or "300").strip()
    try:
        return max(0.0, float(raw))
    except Exception:
        return 300.0


def _ckpt_path(book: str) -> Path:
    return FLOW / f"live_bt_reconcile_{book}_ckpt.json"


def _load_indep_ckpt(book: str, *, day_key: str, asof_ms: int) -> dict[str, Any] | None:
    """Load same-BJ-day independent checkpoint if asof advanced past it."""
    p = _ckpt_path(book)
    if not p.exists():
        return None
    try:
        ck = _load_json(p)
    except Exception:
        return None
    if not isinstance(ck, dict) or not ck.get("ok"):
        return None
    if str(ck.get("day_key") or "") != str(day_key):
        return None
    try:
        prev = int(ck.get("asof_ms") or 0)
    except Exception:
        return None
    if prev <= 0 or prev >= int(asof_ms):
        return None
    return ck


def _seed_from_indep_ckpt(ck: dict[str, Any], *, asof_ms: int) -> dict[str, Any]:
    """Build continue seed from prior independent BT checkpoint."""
    opens: list[dict[str, Any]] = []
    for x in list(ck.get("open") or []):
        if not isinstance(x, dict):
            continue
        inst = str(x.get("inst") or "").strip()
        entry = float(x.get("entry") or x.get("entry_px") or 0)
        entry_ts = int(x.get("entry_ts") or 0)
        margin = float(x.get("margin") or 0)
        if not inst or entry <= 0 or entry_ts <= 0 or margin <= 0:
            continue
        opens.append(
            {
                "inst": inst,
                "side": str(x.get("side") or "short").lower(),
                "entry": entry,
                "entry_ts": entry_ts,
                "margin": margin,
                "peak_ret": float(x.get("peak_ret") or 0),
                "peak_ts": int(x.get("peak_ts") or 0),
                "rank_ret": float(x.get("rank_ret") or 0),
                "sz": float(x.get("sz") or 0),
            }
        )
    trail: dict[str, int] = {}
    for inst, until in dict(ck.get("trail_cool_until") or {}).items():
        try:
            ms = int(until)
        except Exception:
            continue
        if ms > int(asof_ms):
            trail[str(inst)] = ms
    sl: dict[str, int] = {}
    for inst, until in dict(ck.get("sl_cool_until") or {}).items():
        try:
            ms = int(until)
        except Exception:
            continue
        if ms > int(asof_ms):
            sl[str(inst)] = ms
    hedge = str(ck.get("hedge_flow_side") or "").strip().lower()
    if hedge not in {"long", "short"}:
        hedge = ""
    eq0 = float(ck.get("equity_end_realized") or ck.get("eq0") or 0)
    return {
        "eq0": eq0,
        "eq0_src": "indep_ckpt_realized",
        "seed_source": "indep_ckpt",
        "seed_open": opens,
        "seed_trail_cool_until": trail,
        "seed_sl_cool_until": sl,
        "seed_consec_sl_cool_until": int(ck.get("consec_sl_cool_until") or 0),
        "seed_fills_ok_after_ms": int(ck.get("fills_ok_after_ms") or 0),
        "seed_day_regime_tight": ck.get("day_regime_tight"),
        "seed_hedge_flow_side": hedge or None,
        "resume_ms": int(ck.get("asof_ms") or 0),
        "recon_continue": True,
        "from_now": False,
        "day_start_eq": ck.get("day_start_eq"),
        "eq_live": 0,
        "upl_live": 0,
        "ckpt_n_enter_cum": int(ck.get("n_enter_cum") or 0),
    }


def _save_indep_ckpt(
    book: str,
    *,
    day_key: str,
    asof_ms: int,
    bt_book: dict[str, Any],
    prev_cum_enter: int = 0,
) -> None:
    if not bt_book or bt_book.get("error"):
        return
    eq_r = bt_book.get("equity_end_realized")
    if eq_r is None:
        return
    opens = []
    for x in list(bt_book.get("open") or []):
        if not isinstance(x, dict):
            continue
        opens.append(
            {
                "inst": x.get("inst"),
                "side": x.get("side"),
                "entry": x.get("entry"),
                "entry_ts": x.get("entry_ts"),
                "margin": x.get("margin"),
                "peak_ret": x.get("peak_ret"),
                "peak_ts": x.get("peak_ts"),
                "rank_ret": x.get("rank_ret"),
                "sz": x.get("sz"),
            }
        )
    n_enter = int(bt_book.get("n_enter") or 0)
    payload = {
        "ok": True,
        "book": book,
        "day_key": day_key,
        "asof_ms": int(asof_ms),
        "asof_bj": datetime.fromtimestamp(asof_ms / 1000.0, tz=BJ).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "mode": bt_book.get("mode"),
        "eq0": bt_book.get("eq0"),
        "equity_end_realized": float(eq_r),
        "equity_end_mtm": bt_book.get("equity_end_mtm"),
        "open": opens,
        "sl_cool_until": bt_book.get("sl_cool_until_end") or {},
        "trail_cool_until": bt_book.get("trail_cool_until_end") or {},
        "fills_ok_after_ms": int(bt_book.get("fills_ok_after_ms_end") or 0),
        "consec_sl_cool_until": int(bt_book.get("consec_sl_cool_until_end") or 0),
        "day_regime_tight": bt_book.get("day_regime_tight_end"),
        "hedge_flow_side": bt_book.get("hedge_flow_side_end"),
        "n_enter": n_enter,
        "n_enter_cum": int(prev_cum_enter) + n_enter,
        "n_open": bt_book.get("n_open"),
    }
    FLOW.mkdir(parents=True, exist_ok=True)
    path = _ckpt_path(book)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _sleep_past_live_hour_open(lag_sec: float) -> None:
    """Wait out BJ hour-open window so 1H K / freeze tip can finish first."""
    lag = max(0.0, float(lag_sec))
    if lag <= 0:
        return
    while True:
        now = datetime.now(tz=BJ)
        sec_into = now.minute * 60 + now.second + now.microsecond / 1e6
        if sec_into >= lag:
            return
        wait = lag - sec_into + 0.5
        print(
            f"RECON_LOOP wait 1H tip/freeze window "
            f"sec_into={sec_into:.0f} sleep={wait:.0f}s "
            f"(lag={lag:.0f}s 给拉K算冻榜)",
            flush=True,
        )
        time.sleep(min(max(1.0, wait), 60.0))


def _load_json(p: Path) -> dict[str, Any]:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return {}


def _rec_get(rec: dict[str, Any], lc: dict[str, Any], key: str, default: Any = None) -> Any:
    """live_cfg overrides top-level recommend."""
    if key in lc and lc.get(key) is not None:
        return lc.get(key)
    if key in rec and rec.get(key) is not None:
        return rec.get(key)
    stack = rec.get("stack") if isinstance(rec.get("stack"), dict) else {}
    if key in stack and stack.get(key) is not None:
        return stack.get(key)
    return default


def _f(rec: dict[str, Any], lc: dict[str, Any], key: str, default: float = 0.0) -> float:
    try:
        return float(_rec_get(rec, lc, key, default) or default)
    except Exception:
        return float(default)


def _f_keep0(rec: dict[str, Any], lc: dict[str, Any], key: str, default: float) -> float:
    """Like ``_f`` but keep an explicit 0 (``or default`` would wipe it)."""
    v = _rec_get(rec, lc, key, None)
    if v is None or v == "":
        return float(default)
    try:
        return float(v)
    except Exception:
        return float(default)


def _b(rec: dict[str, Any], lc: dict[str, Any], key: str, default: bool = False) -> bool:
    v = _rec_get(rec, lc, key, default)
    if isinstance(v, bool):
        return v
    if v is None:
        return bool(default)
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def _i(rec: dict[str, Any], lc: dict[str, Any], key: str, default: int = 0) -> int:
    try:
        return int(_rec_get(rec, lc, key, default) or default)
    except Exception:
        return int(default)


def _gate_f(gates: dict[str, Any], key: str, default: float) -> float:
    """Read gate float; preserve explicit 0.0 (``or default`` would wipe it)."""
    if key in gates and gates.get(key) is not None:
        try:
            return float(gates.get(key))
        except Exception:
            return float(default)
    return float(default)


def _full_ac_stack_kwargs(rec: dict[str, Any]) -> dict[str, Any]:
    """Full A/C/D recommend stack (parity with live / ledger baseline BT)."""
    lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
    gates = rec.get("gates") if isinstance(rec.get("gates"), dict) else {}
    soft = _f(rec, lc, "day_flow_btc_thr", 0.01)
    bj01_on = _b(rec, lc, "bj01_rev_entry", False)
    # consec_sl may be nested dict (D baseline) or flat keys (older A/C)
    consec = rec.get("consec_sl") if isinstance(rec.get("consec_sl"), dict) else {}
    if not consec and isinstance(lc.get("consec_sl"), dict):
        consec = lc.get("consec_sl") or {}
    consec_on = bool(consec.get("enabled")) if "enabled" in consec else (
        _i(rec, lc, "consec_sl_cap", 0) > 0
    )
    if consec_on:
        consec_cap = max(0, int(consec.get("cap") or _i(rec, lc, "consec_sl_cap", 2) or 2))
        try:
            cool_sec = float(consec.get("cool_sec") or 0)
        except Exception:
            cool_sec = 0.0
        consec_cool_h = (
            cool_sec / 3600.0
            if cool_sec > 0
            else max(0.0, _f(rec, lc, "consec_sl_cool_h", 1.0))
        )
        consec_flat = (
            bool(consec["flat"])
            if "flat" in consec
            else _b(rec, lc, "consec_sl_flat", True)
        )
    else:
        consec_cap = max(0, _i(rec, lc, "consec_sl_cap", 0))
        consec_cool_h = max(0.0, _f(rec, lc, "consec_sl_cool_h", 1.0))
        consec_flat = _b(rec, lc, "consec_sl_flat", True)
    # skip_dd_6h: gates / stack / top (D baseline = 0)
    skip_dd = _f(rec, lc, "skip_dd_6h", -1.0)
    if skip_dd < 0:
        try:
            skip_dd = float(gates.get("skip_dd_6h")) if gates.get("skip_dd_6h") is not None else 0.10
        except Exception:
            skip_dd = 0.10
    displace_v = _rec_get(rec, lc, "board_displace_filter", None)
    if displace_v is None:
        displace = bool(
            gates.get("board_displace_filter")
            if gates.get("board_displace_filter") is not None
            else (rec.get("board_displace") or {}).get("enabled", True)
            if isinstance(rec.get("board_displace"), dict)
            else True
        )
    else:
        displace = bool(displace_v) if not isinstance(displace_v, str) else (
            displace_v.strip().lower() in {"1", "true", "yes", "on"}
        )
    out = {
        "day_flow_mode": str(
            _rec_get(rec, lc, "day_flow_mode", "hedge_day_open") or "hedge_day_open"
        ),
        "day_flow_btc_thr": soft,
        "day_flow_btc_thr_short": max(0.0, _f(rec, lc, "day_flow_btc_thr_short", 0.0)),
        "majors_ref": str(_rec_get(rec, lc, "majors_ref", "both") or "both"),
        "hedge_flip_free_slots": max(0, _i(rec, lc, "hedge_flip_free_slots", 4)),
        "major_up_flip_long": _b(rec, lc, "major_up_flip_long", True),
        "major_flip_long_min_btc": max(
            0.0, _f(rec, lc, "major_flip_long_min_btc", 0.0)
        ),
        "flat_short_on_major_up": _b(rec, lc, "flat_short_on_major_up", True),
        "major_reclaim_day_open": _b(rec, lc, "major_reclaim_day_open", True),
        "major_up_sticky_day": _b(rec, lc, "major_up_sticky_day", False),
        "skip_major_up": max(0.0, _f(rec, lc, "skip_major_up", 0.0)),
        "skip_major_mode": str(
            _rec_get(rec, lc, "skip_major_mode", "either") or "either"
        ),
        "major_flat_min_btc": max(0.0, _f(rec, lc, "major_flat_min_btc", 0.0)),
        "major_flat_only_if_flow_long": _b(
            rec, lc, "major_flat_only_if_flow_long", False
        ),
        "major_flat_short_cool_h": max(0.0, _f(rec, lc, "major_flat_short_cool_h", 2.0)),
        "flat_all_bj_open": _b(rec, lc, "flat_all_bj_open", False),
        "flat_loss_bj_open": _b(rec, lc, "flat_loss_bj_open", True),
        "short_sl_board_cool_bj_day": _b(rec, lc, "short_sl_board_cool_bj_day", True),
        "consec_sl_cap": consec_cap,
        "consec_sl_cool_h": consec_cool_h,
        "consec_sl_flat": consec_flat,
        "daily_sl_cap": max(0, _i(rec, lc, "daily_sl_cap", 0)),
        "daily_loss_frac": max(0.0, _f(rec, lc, "daily_loss_frac", 0.0)),
        "day_pnl_regime": _b(rec, lc, "day_pnl_regime", True),
        "day_regime_anchor": str(
            _rec_get(rec, lc, "day_regime_anchor", "majors_align") or "majors_align"
        ),
        "day_regime_tight_block_entry": _b(
            rec, lc, "day_regime_tight_block_entry", True
        ),
        "day_regime_red_thr": max(0.0, _f(rec, lc, "day_regime_red_thr", soft)),
        "day_regime_recover_thr": max(
            0.0, _f(rec, lc, "day_regime_recover_thr", max(0.5 * soft, 0.002))
        ),
        "day_green_trail_arm": max(0.0, _f(rec, lc, "day_green_trail_arm", 0.0)),
        "day_green_trail_gap": max(0.0, _f(rec, lc, "day_green_trail_gap", 0.0)),
        "div_exit_thr": max(0.0, _f(rec, lc, "div_exit_thr", 0.02)),
        "div_entry_thr": max(0.0, _f(rec, lc, "div_entry_thr", 0.02)),
        "div_entry_max_lead": max(0.0, _f(rec, lc, "div_entry_max_lead", 0.05)),
        "div_exit_min_btc": max(0.0, _f(rec, lc, "div_exit_min_btc", 0.008)),
        "div_exit_min_hold_sec": max(0.0, _f(rec, lc, "div_exit_min_hold_sec", 1800.0)),
        "div_cool_h": max(0.0, _f(rec, lc, "div_cool_h", 1.0)),
        "div_exit_keep_profit": _b(rec, lc, "div_exit_keep_profit", True),
        "div_lookback_h": max(0.0, _f(rec, lc, "div_lookback_h", 2.0)),
        "div_keep_when_loose": _b(rec, lc, "div_keep_when_loose", False),
        "board_displace_filter": bool(displace),
        # bj01 禁止小时内补仓（引擎内也会强制）
        "allow_mid_refill": (
            False if bj01_on else _b(rec, lc, "allow_mid_refill", True)
        ),
        "skip_dd_6h": max(0.0, float(skip_dd)),
        # Old path: never replay live anytime short-board bug.
        "force_entry_short": False,
        # D 打板基线 / 结构刀
        "flat_bj_carry_1h": _b(rec, lc, "flat_bj_carry_1h", False),
        "skip_board_head": max(0, _i(rec, lc, "skip_board_head", 0)),
        "dom_amp_ratio": max(0.0, _f(rec, lc, "dom_amp_ratio", 1.0)),
        "dom_count_margin": max(0, _i(rec, lc, "dom_count_margin", 0)),
        "dom_bidirectional": _b(rec, lc, "dom_bidirectional", False),
        "major_up_policy": str(_rec_get(rec, lc, "major_up_policy", "") or ""),
        "major_up_thr_no_entry": _b(rec, lc, "major_up_thr_no_entry", False),
        "peak_stall_min": max(0.0, _f_keep0(rec, lc, "peak_stall_min", 0.0)),
        "peak_stall_cap": max(0.0, _f_keep0(rec, lc, "peak_stall_cap", 0.01)),
        "bj01_rev_entry": bj01_on,
        "bj01_entry_hours": (
            list(_rec_get(rec, lc, "bj01_entry_hours", [0, 1]) or [0, 1])
            if bj01_on
            else list(_rec_get(rec, lc, "bj01_entry_hours", []) or [])
        ),
        "bj01_wave_n": max(1, _i(rec, lc, "bj01_wave_n", 3)),
        "bj01_dom_amp_ratio": max(1.0, _f(rec, lc, "bj01_dom_amp_ratio", 1.0)),
        "bj01_min_abs_ret": max(0.0, _f(rec, lc, "bj01_min_abs_ret", 0.02)),
        "bj01_ticker_24h_min_abs": max(
            0.0, _f(rec, lc, "bj01_ticker_24h_min_abs", 0.0)
        ),
        "bj01_long_max_abs_ret": max(0.0, _f(rec, lc, "bj01_long_max_abs_ret", 0.0)),
        "bj01_turn_thr": max(0.0, _f(rec, lc, "bj01_turn_thr", 0.0)),
        "bj01_scan_n": max(1, _i(rec, lc, "bj01_scan_n", 80)),
        "bj01_pad_other": _b(rec, lc, "bj01_pad_other", True),
        "bj01_skip_head_long_only": _b(rec, lc, "bj01_skip_head_long_only", False),
        "bj01_skip_h1_after_h0_long_div": _b(
            rec, lc, "bj01_skip_h1_after_h0_long_div", False
        ),
        "daily_sl_flat": _b(rec, lc, "daily_sl_flat", False),
        "entry_btc_lag_skip": max(0.0, _f(rec, lc, "entry_btc_lag_skip", 0.0)),
        "entry_btc_lag_min": max(0, _i(rec, lc, "entry_btc_lag_min", 0)),
        "entry_btc_lag_long_only": _b(rec, lc, "entry_btc_lag_long_only", False),
        # sm08L：缺省关浅 MAE / 关 thin；有 recommend 才开。多侧 dd 缺省不传，引擎跟空侧。
        "bj01_thin_mode": str(
            _rec_get(rec, lc, "bj01_thin_mode", "") or ""
        ).strip().lower(),
        "bj01_thin_vol_pct": _f_keep0(rec, lc, "bj01_thin_vol_pct", 0.5),
        "bj01_mild_ar": max(0.0, _f_keep0(rec, lc, "bj01_mild_ar", 0.10)),
        "bj01_enter_head_skip": _b(rec, lc, "bj01_enter_head_skip", False),
        "shallow_mae_thr": max(0.0, _f_keep0(rec, lc, "shallow_mae_thr", 0.0)),
        "shallow_mae_peak_cap": max(
            0.0, _f_keep0(rec, lc, "shallow_mae_peak_cap", 0.01)
        ),
        "shallow_mae_long_only": _b(rec, lc, "shallow_mae_long_only", False),
        "poll_sec": max(1.0, _f(rec, lc, "poll_sec", 30.0)),
        # None omitted → BT legacy (=poll_sec). Explicit 0 = no t_hit wait.
        **(
            {"entry_refill_wait_sec": _f_keep0(rec, lc, "entry_refill_wait_sec", 0.0)}
            if _rec_get(rec, lc, "entry_refill_wait_sec", None) is not None
            else {}
        ),
    }
    dd_long = _rec_get(rec, lc, "skip_dd_6h_long", None)
    if dd_long is None and gates.get("skip_dd_6h_long") is not None:
        dd_long = gates.get("skip_dd_6h_long")
    if dd_long is not None and dd_long != "":
        try:
            out["skip_dd_6h_long"] = max(0.0, float(dd_long))
        except Exception:
            pass
    return out


def _infer_book(account: str) -> str:
    s = (account or "").strip()
    if not s:
        return ""
    u = s.upper()
    if u in BOOK_REC:
        return u
    if len(s) >= 2 and s[0].upper() in BOOK_IDS and s[1] in "0123456789_-.":
        return s[0].upper()
    return ""


def _find_live_latest(
    account: str = "", book: str = ""
) -> tuple[str, Path, Path]:
    """Prefer explicit account, else newest under book prefix, else newest overall."""
    want = (account or TARGET_ACCOUNT or "").strip()
    want_book = (book or TARGET_BOOK or "").strip().upper()
    acc_root = ROOT / "runs" / "accounts"
    if want:
        d = acc_root / want
        latest = d / "live_board_crush_latest.json"
        state = d / "live_board_crush_state.json"
        if latest.exists():
            return want, latest, state
    best: tuple[str, Path, Path, float] | None = None
    if acc_root.is_dir():
        for d in sorted(acc_root.iterdir()):
            if not d.is_dir():
                continue
            if want_book in BOOK_IDS:
                b = _infer_book(d.name)
                if b != want_book:
                    continue
            latest = d / "live_board_crush_latest.json"
            state = d / "live_board_crush_state.json"
            if not latest.exists():
                continue
            mtime = latest.stat().st_mtime
            if best is None or mtime > best[3]:
                best = (d.name, latest, state, mtime)
    if best:
        return best[0], best[1], best[2]
    # No live latest for this book yet — still return book-shaped paths (not root flip05).
    if want_book in BOOK_IDS:
        # Prefer named env stem if present under accounts/
        prefer = ""
        if acc_root.is_dir():
            for d in sorted(acc_root.iterdir()):
                if d.is_dir() and _infer_book(d.name) == want_book:
                    prefer = d.name
                    break
        aid = prefer or want_book
        d = acc_root / aid
        return (
            aid,
            d / "live_board_crush_latest.json",
            d / "live_board_crush_state.json",
        )
    return (
        "default",
        ROOT / "runs" / "live_board_crush_latest.json",
        ROOT / "runs" / "live_board_crush_state.json",
    )


_VOL_IDX_CACHE: dict[int, Any] = {}


def _load_maps() -> dict[str, Any]:
    """Full-universe 1H maps (expensive). Warm once; tip-merge each tick."""
    import retest_F_live_now as bt

    t0 = time.time()
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    _VOL_IDX_CACHE.clear()
    print(
        f"RECON maps loaded n_inst={len(maps)} sec={time.time() - t0:.1f}",
        flush=True,
    )
    return maps


def _maps_hour_coverage(maps: dict[str, Any], hour_ts: int) -> tuple[int, int]:
    """Return (n_inst_with_hour_bar, n_maps)."""
    ht = int(hour_ts)
    n_hit = 0
    n_all = 0
    for m in maps.values():
        if not isinstance(m, dict):
            continue
        n_all += 1
        if ht in m:
            n_hit += 1
    return n_hit, n_all


def _maps_has_hour(maps: dict[str, Any], hour_ts: int) -> bool:
    """True when enough of the universe has asof hour open (board_open_nh usable).

    Do not early-return on BTC alone — that left freeze_parity at bt_n≈1 after tip.
    """
    n_hit, n_all = _maps_hour_coverage(maps, hour_ts)
    if n_all <= 0:
        return False
    # Need a real Top250-capable pool, not just majors.
    need = max(80, int(0.25 * n_all))
    return n_hit >= need


def _merge_maps_from_disk_tip(
    maps: dict[str, Any], *, lookback_h: int = 36
) -> int:
    """Merge latest local 1H rows into in-memory maps (live tip already on disk).

    Also **add** short-history coins live already wrote that were missing at
    warm-load (e.g. CT/QUANT under old MIN_BARS=48).
    """
    from okxuai.history import load_stored_candles, panel_min_1h_bars

    lb = max(8, int(lookback_h))
    n_bar = 0
    n_inst = 0
    n_new = 0
    # Existing warm keys
    for inst in list(maps.keys()):
        try:
            rows = load_stored_candles(str(inst), "1H")
        except Exception:
            continue
        if not rows:
            continue
        m = maps[inst]
        if not isinstance(m, dict):
            continue
        changed = False
        for r in rows[-(lb + 5) :]:
            try:
                ts = int(float(r[0]))
            except Exception:
                continue
            prev = m.get(ts)
            if prev is None or list(prev) != list(r):
                m[ts] = r
                n_bar += 1
                changed = True
        if changed:
            n_inst += 1
    # Disk files not in maps yet (new listing / was below old MIN_BARS)
    cdir = ROOT / "data" / "candles"
    min_bars = int(panel_min_1h_bars())
    if cdir.is_dir():
        for p in cdir.glob("*_USDT_SWAP_1H.json"):
            stem = p.name[: -len("_1H.json")]
            parts = stem.split("_")
            if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
                continue
            inst = f"{'_'.join(parts[:-2])}-USDT-SWAP"
            if inst in maps:
                continue
            try:
                rows = load_stored_candles(inst, "1H")
            except Exception:
                continue
            if len(rows) < min_bars:
                continue
            maps[inst] = {int(float(r[0])): r for r in rows if r}
            n_new += 1
            n_bar += len(maps[inst])
    if n_bar or n_new:
        _VOL_IDX_CACHE.clear()
    if n_new:
        print(f"RECON maps +new_disk_inst={n_new} (live tip on disk)", flush=True)
    return n_bar


def _http_tip_1h_all(*, tip_limit: int = 48, workers: int = 8) -> int:
    """OKX tip-refresh all local USDT-SWAP 1H (only when disk still lacks asof hour)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from okxuai.history import ensure_candles

    cdir = ROOT / "data" / "candles"
    insts: list[str] = []
    if cdir.is_dir():
        for p in cdir.glob("*_USDT_SWAP_1H.json"):
            stem = p.name[: -len("_1H.json")]
            parts = stem.split("_")
            if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
                continue
            insts.append(f"{'_'.join(parts[:-2])}-USDT-SWAP")
    if not insts:
        return 0
    w = max(1, min(int(workers), 16))
    t0 = time.time()

    def _one(inst: str) -> None:
        ensure_candles(
            inst, "1H", limit=tip_limit + 5, tip_limit=tip_limit, refresh_tip=True
        )

    with ThreadPoolExecutor(max_workers=w) as ex:
        futs = [ex.submit(_one, i) for i in insts]
        for f in as_completed(futs):
            try:
                f.result()
            except Exception:
                pass
    print(
        f"RECON tip 1H HTTP n={len(insts)} workers={w} sec={time.time() - t0:.1f}",
        flush=True,
    )
    return len(insts)


def _ensure_maps_asof_hour(maps: dict[str, Any], asof: datetime) -> dict[str, Any]:
    """Keep warm maps current for board_open_nh at asof hour (fix freeze bt_n=0)."""
    hour_ts = int(
        asof.astimezone(BJ).replace(minute=0, second=0, microsecond=0).timestamp()
        * 1000
    )
    n0, n_all = _maps_hour_coverage(maps, hour_ts)
    if _maps_has_hour(maps, hour_ts):
        return maps
    t0 = time.time()
    n = _merge_maps_from_disk_tip(maps, lookback_h=36)
    n1, _ = _maps_hour_coverage(maps, hour_ts)
    print(
        f"RECON maps disk-tip merge bars={n} hour={hour_ts} "
        f"cover={n0}->{n1}/{n_all} sec={time.time() - t0:.1f}",
        flush=True,
    )
    if _maps_has_hour(maps, hour_ts):
        return maps
    # Disk still thin (live tip lagging / only majors) → HTTP tip then merge
    if str(os.environ.get("BT_SKIP_TIP") or "").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        _http_tip_1h_all(tip_limit=48, workers=8)
        n2 = _merge_maps_from_disk_tip(maps, lookback_h=36)
        n3, _ = _maps_hour_coverage(maps, hour_ts)
        print(
            f"RECON maps after HTTP tip merge bars={n2} cover={n3}/{n_all} "
            f"ok={_maps_has_hour(maps, hour_ts)}",
            flush=True,
        )
    else:
        print("RECON maps tip skipped (BT_SKIP_TIP=1)", flush=True)
    return maps


def _vol_idx_for(maps: dict[str, Any]) -> Any:
    """Process-local vol prefix cache (maps id → build_vol_prefix)."""
    import retest_F_live_now as bt

    key = id(maps)
    hit = _VOL_IDX_CACHE.get(key)
    if hit is not None:
        return hit
    t0 = time.time()
    out = bt.build_vol_prefix(maps)
    _VOL_IDX_CACHE.clear()
    _VOL_IDX_CACHE[key] = out
    print(f"RECON vol_idx built n={len(out)} sec={time.time() - t0:.1f}", flush=True)
    return out


def _live_freeze_rets(
    live: dict[str, Any], *, hour_key: str, want_kind: str
) -> tuple[dict[str, float], str]:
    """Live entry freeze rets for asof hour: latest.board_freeze → disk cache."""
    bf = live.get("board_freeze") if isinstance(live.get("board_freeze"), dict) else {}
    if (
        str(bf.get("hour_key") or "") == hour_key
        and (not want_kind or str(bf.get("kind") or "") in {"", want_kind})
        and isinstance(bf.get("rets"), dict)
        and bf.get("rets")
    ):
        rets = {str(k): float(v) for k, v in bf["rets"].items()}
        return rets, f"live_latest:{bf.get('kind') or want_kind}"
    try:
        from okxuai.live_board_crush import _load_entry_freeze_disk

        disk = _load_entry_freeze_disk(hour_key, want_kind or "1h")
        if isinstance(disk, dict) and disk.get("rets"):
            rets = {str(k): float(v) for k, v in dict(disk["rets"]).items()}
            return rets, f"disk_freeze_cache:{want_kind or '1h'}"
    except Exception as e:
        return {}, f"disk_err:{e!r}"
    return {}, "missing"


def _freeze_parity(
    *,
    live: dict[str, Any],
    maps: dict[str, Any],
    rec: dict[str, Any],
    asof: datetime,
) -> dict[str, Any]:
    """Compare live hour freeze vs BT ``board_open_nh`` (same formula as independent book)."""
    import retest_F_live_now as bt

    lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
    gates = rec.get("gates") if isinstance(rec.get("gates"), dict) else {}
    rank_1h = bool(
        rec.get("board_rank_1h")
        if rec.get("board_rank_1h") is not None
        else lc.get("board_rank_1h")
        if lc.get("board_rank_1h") is not None
        else False
    )
    want_kind = "1h" if rank_1h else "ticker"
    rank_h = int(lc.get("board_rank_h") or rec.get("board_rank_h") or 6)
    min_vol = _gate_f(gates, "min_vol", 20e6)
    min_abs = _gate_f(gates, "min_abs_ret", 0.05)
    max_abs = _gate_f(gates, "max_abs_ret", 0.0)
    top_n = int(lc.get("top_n") or rec.get("top_n") or 5)
    hour_key = asof.astimezone(BJ).strftime("%Y-%m-%dT%H")
    hour_ts = int(
        asof.astimezone(BJ).replace(minute=0, second=0, microsecond=0).timestamp()
        * 1000
    )

    live_rets, live_src = _live_freeze_rets(live, hour_key=hour_key, want_kind=want_kind)
    out: dict[str, Any] = {
        "ok": False,
        "hour_key": hour_key,
        "want_kind": want_kind,
        "rank_h": rank_h,
        "min_vol": min_vol,
        "live_src": live_src,
        "live_n": len(live_rets),
        "bt_n": 0,
        "overlap": 0,
        "live_only_n": 0,
        "bt_only_n": 0,
        "jaccard": 0.0,
        "exact_rets": 0,
        "max_abs_dret": None,
        "short_top_live": [],
        "short_top_bt": [],
        "long_top_live": [],
        "long_top_bt": [],
        "short_top_eq": False,
        "long_top_eq": False,
        "note": "",
    }
    if not live_rets:
        out["note"] = f"live freeze missing ({live_src}) hour={hour_key} kind={want_kind}"
        return out
    if not rank_1h:
        out["note"] = "ticker freeze mode — skip BT board_open_nh compare"
        out["ok"] = True  # nothing to compare; not a fail
        return out

    try:
        vol_idx = _vol_idx_for(maps)
        board = bt.board_open_nh(
            maps,
            hour_ts,
            vol_idx=vol_idx,
            rank_h=rank_h,
            min_board_vol=min_vol,
            liquid_n=250,
        )
        bt_rets = {str(k): float(v) for k, v in (board.get("rets") or {}).items()}
    except Exception as e:
        out["note"] = f"BT board_open_nh failed: {e!r}"
        return out

    sl, sb = set(live_rets), set(bt_rets)
    both = sl & sb
    union = sl | sb
    diffs = [abs(live_rets[k] - bt_rets[k]) for k in both]
    exact = sum(1 for d in diffs if d < 1e-12)

    def _gate_ok(v: float) -> bool:
        a = abs(float(v))
        if a + 1e-15 < min_abs:
            return False
        if max_abs > 1e-15 and a - 1e-15 > max_abs:
            return False
        return True

    def _top(rets: dict[str, float], *, long: bool) -> list[tuple[str, float]]:
        items = [
            (k, float(v))
            for k, v in rets.items()
            if _gate_ok(float(v)) and ((float(v) > 0) if long else (float(v) < 0))
        ]
        items.sort(key=lambda kv: kv[1], reverse=long)
        return [(k.split("-")[0], round(v, 4)) for k, v in items[: max(1, top_n)]]

    short_l, short_b = _top(live_rets, long=False), _top(bt_rets, long=False)
    long_l, long_b = _top(live_rets, long=True), _top(bt_rets, long=True)
    live_only = sorted(x.split("-")[0] for x in (sl - sb))[:8]
    bt_only = sorted(x.split("-")[0] for x in (sb - sl))[:8]
    jaccard = (len(both) / len(union)) if union else 1.0
    set_eq = sl == sb
    rets_eq = set_eq and exact == len(both) and len(both) > 0
    top_eq = short_l == short_b and long_l == long_b
    # Entry-relevant: TopN after gate must match. Full-universe set can drift
    # at hour tip (live tip scan vs local 1H quote-vol) without changing picks.
    ok = bool(top_eq) and len(live_rets) > 0 and len(bt_rets) > 0
    out.update(
        {
            "ok": ok,
            "set_ok": bool(rets_eq),
            "bt_n": len(bt_rets),
            "overlap": len(both),
            "live_only_n": len(sl - sb),
            "bt_only_n": len(sb - sl),
            "live_only": live_only,
            "bt_only": bt_only,
            "jaccard": round(jaccard, 4),
            "exact_rets": exact,
            "max_abs_dret": round(max(diffs), 8) if diffs else 0.0,
            "short_top_live": short_l,
            "short_top_bt": short_b,
            "long_top_live": long_l,
            "long_top_bt": long_b,
            "short_top_eq": short_l == short_b,
            "long_top_eq": long_l == long_b,
            "note": (
                f"freeze={'OK' if ok else 'DRIFT'} hour={hour_key} "
                f"live_n={len(live_rets)} bt_n={len(bt_rets)} "
                f"overlap={len(both)} jaccard={jaccard:.3f} "
                f"set_ok={rets_eq} exact_rets={exact}/{len(both)} "
                f"max|dret|={max(diffs) if diffs else 0:.2e} "
                f"short_top_eq={short_l == short_b} long_top_eq={long_l == long_b}"
                + (f" live_only={live_only}" if live_only else "")
                + (f" bt_only={bt_only}" if bt_only else "")
            ),
        }
    )
    return out


def _bt_day_flow_and_major(
    now: datetime, maps: dict[str, Any] | None = None
) -> dict[str, Any]:
    import retest_F_live_now as bt
    from okxuai.live_board_regime import (
        btc_prior_day_ret,
        build_bj_daily_closes,
        day_flow_side_jobs,
    )

    owned = False
    if maps is None:
        maps = _load_maps()
        owned = True
    day = now.astimezone(BJ).strftime("%Y-%m-%d")
    btc_m = maps.get("BTC-USDT-SWAP") or {}
    rows: list[tuple[int, float]] = []
    for ts, row in btc_m.items():
        try:
            c = float(row[4]) if len(row) > 4 else float(row[-1])
            rows.append((int(ts), c))
        except Exception:
            continue
    rows.sort()
    closes = build_bj_daily_closes(rows)
    prior = btc_prior_day_ret(closes, day)
    thr = 0.01
    mode = "hedge_day_open"
    try:
        rec = _load_json(ROOT / "runs" / REC_NAME)
        lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
        thr = float(
            lc.get("day_flow_btc_thr")
            or rec.get("day_flow_btc_thr")
            or 0.01
        )
        mode = str(
            lc.get("day_flow_mode") or rec.get("day_flow_mode") or "hedge_day_open"
        ).strip().lower()
    except Exception:
        pass
    jobs = day_flow_side_jobs(mode, btc_ret=prior, thr=thr, max_slots=8)

    try:
        dt0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
        t0 = int(dt0.timestamp() * 1000)
    except Exception:
        t0 = 0
    o0 = 0.0
    for t in range(t0, t0 + bt.DAY_MS, bt.HOUR_MS):
        row = btc_m.get(int(t))
        if row and float(row[1]) > 0:
            o0 = float(row[1])
            break
    hour_ts = (int(now.timestamp() * 1000) // bt.HOUR_MS) * bt.HOUR_MS
    last = 0.0
    row_h = btc_m.get(hour_ts)
    if row_h and float(row_h[1]) > 0:
        last = float(row_h[1])
    if last <= 0 and rows:
        last = float(rows[-1][1])
    major_up = False
    major_ret = None
    if o0 > 0 and last > 0:
        major_ret = last / o0 - 1.0
        major_up = float(major_ret) > 0.015

    out = {
        "day": day,
        "btc_prior_day_ret": prior,
        "day_flow_jobs": jobs,
        "day_flow_sides": [s for s, _ in jobs],
        "btc_bj_day_open": o0 or None,
        "btc_last_approx": last or None,
        "major_ret_day_open": major_ret,
        "major_up": major_up,
        "hour_ts": hour_ts,
        "n_btc_bars": len(btc_m),
        "_maps": maps,
        "_maps_owned": owned,
    }
    return out


def _live_exchange_positions(account: str) -> list[dict[str, Any]]:
    """Live SWAP positions with exchange upl / mark (authoritative PnL)."""
    from dotenv import dotenv_values

    from okxuai.client import OkxClient

    env_path = ROOT / "accounts" / f"{account}.env"
    if not env_path.exists():
        env_path = ROOT / ".env"
    raw = dotenv_values(env_path)
    env = {str(k).lstrip("\ufeff"): str(v) for k, v in raw.items() if k and v is not None}
    key = (env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip()
    secret = (env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or "").strip()
    phrase = (
        env.get("OKX_LIVE_API_PASSPHRASE")
        or env.get("OKX_API_PASSPHRASE")
        or env.get("OKX_LIVE_PASSPHRASE")
        or env.get("OKX_PASSPHRASE")
        or ""
    ).strip()
    if not (key and secret and phrase):
        raise RuntimeError("missing OKX api credentials for positions")
    demo = str(env.get("OKX_DEMO") or env.get("DEMO") or "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    cli = OkxClient(
        api_key=key, api_secret=secret, passphrase=phrase, demo=demo
    )
    resp = cli.get_positions(inst_type="SWAP")
    if isinstance(resp, dict):
        rows = list(resp.get("data") or [])
    elif isinstance(resp, list):
        rows = resp
    else:
        rows = []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            pos = float(r.get("pos") or 0)
        except Exception:
            pos = 0.0
        if abs(pos) < 1e-12:
            continue
        inst = str(r.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        side = str(r.get("posSide") or "").lower()
        if side not in {"long", "short"}:
            side = "long" if pos > 0 else "short"
        try:
            entry = float(r.get("avgPx") or 0)
            mark = float(r.get("markPx") or r.get("last") or 0)
            upl = float(r.get("upl") or 0)
            upl_ratio = float(r.get("uplRatio") or 0)
            margin = float(r.get("margin") or r.get("imr") or 0)
        except Exception:
            continue
        out.append(
            {
                "inst": inst,
                "side": side,
                "entry": entry,
                "mark": mark,
                "upl": round(upl, 4),
                "upl_pct": round(upl_ratio * 100.0, 3),
                "margin": round(margin, 4),
                "sz": abs(pos),
                "source": "exchange",
            }
        )
    out.sort(key=lambda x: x["inst"])
    return out


def _live_positions_from_state(
    legs: list[dict[str, Any]],
    *,
    lever: float = 5.0,
) -> list[dict[str, Any]]:
    """Fallback: state/latest legs + public ticker last → approx upl."""
    import requests

    insts = []
    for x in legs:
        if not isinstance(x, dict):
            continue
        inst = str(x.get("inst_id") or x.get("inst") or "")
        if inst:
            insts.append(inst)
    if not insts:
        return []
    marks: dict[str, float] = {}
    try:
        r = requests.get(
            "https://www.okx.com/api/v5/market/tickers",
            params={"instType": "SWAP"},
            timeout=20,
        )
        r.raise_for_status()
        for row in (r.json() or {}).get("data") or []:
            iid = str(row.get("instId") or "")
            if iid in insts:
                try:
                    marks[iid] = float(row.get("last") or 0)
                except Exception:
                    pass
    except Exception:
        marks = {}

    out: list[dict[str, Any]] = []
    for x in legs:
        if not isinstance(x, dict):
            continue
        inst = str(x.get("inst_id") or x.get("inst") or "")
        if not inst:
            continue
        side = str(x.get("side") or "short").lower()
        entry = float(x.get("entry") or x.get("entry_px") or x.get("avgPx") or 0)
        mark = float(marks.get(inst) or 0)
        sz = float(x.get("sz") or 0)
        if entry <= 0:
            continue
        # SSL/ticker miss: still emit row so open-set/side compare works offline.
        if mark <= 0:
            mark = entry
            px_ret = 0.0
            upl = 0.0
        elif side == "long":
            px_ret = mark / entry - 1.0
            upl = sz * (mark - entry)
        else:
            px_ret = (entry - mark) / entry
            upl = sz * (entry - mark)
        # Prefer: upl ≈ sz * (entry-mark) for short linear USDT-margined when ctVal=1
        margin = float(x.get("margin") or 0)
        if margin <= 0 and abs(px_ret) > 1e-12 and abs(upl) > 1e-12:
            margin = abs(upl / (px_ret * lever)) if lever else 0.0
        out.append(
            {
                "inst": inst,
                "side": side,
                "entry": entry,
                "mark": mark,
                "upl": round(upl, 4),
                "upl_pct": round(px_ret * 100.0, 3),
                "margin": round(margin, 4),
                "sz": sz,
                "source": "state+ticker" if marks.get(inst) else "state_only",
            }
        )
    out.sort(key=lambda x: x["inst"])
    return out


def _unix_to_ms(v: float | int) -> int:
    """Live cool maps are unix seconds; BT uses ms. Pass-through if already ms."""
    try:
        x = float(v)
    except Exception:
        return 0
    if x <= 0:
        return 0
    # heuristic: < 1e12 → seconds
    if x < 1e12:
        return int(x * 1000.0)
    return int(x)


def _day_open_snap_path(account: str, now_ms: int) -> Path:
    dt = datetime.fromtimestamp(int(now_ms) / 1000.0, tz=BJ)
    return (
        ROOT
        / "runs"
        / "accounts"
        / account
        / "hour_snaps"
        / f"{dt.strftime('%Y-%m-%d')}T00.json"
    )


def _opened_ts_to_ms(opened: Any, *, fallback_ms: int) -> int:
    try:
        opened_f = float(opened)
    except Exception:
        opened_f = 0.0
    if opened_f > 1e12:
        return int(opened_f)
    if opened_f > 0:
        return int(opened_f * 1000.0)
    return int(fallback_ms)


def _seed_from_live(
    *,
    account: str,
    live_pos: list[dict[str, Any]],
    state: dict[str, Any],
    live: dict[str, Any],
    now_ms: int,
    max_slots: int = 8,
) -> dict[str, Any]:
    """BT seed = **current live book** (opens + equity + cools + peak).

    Default reconcile starts from now; do not project day-open snap unless
    ``RECON_SEED_DAY_OPEN=1``.
    """
    day_open_mode = str(os.getenv("RECON_SEED_DAY_OPEN") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if day_open_mode:
        return _seed_from_day_open_snap(
            account=account,
            live_pos=live_pos,
            state=state,
            live=live,
            now_ms=now_ms,
            max_slots=max_slots,
        )

    eq_live_now = float(live.get("equity") or 0)
    upl_now = sum(float(x.get("upl") or 0) for x in live_pos)
    # realized for BT eq0 (open UPL sits on legs / endpoint compare)
    eq0 = eq_live_now - upl_now if eq_live_now > 0 else 500.0
    if eq0 <= 0:
        eq0 = max(100.0, eq_live_now or 500.0)
    eq0_src = "live_now_realized"

    try:
        day_start_eq = float(
            live.get("day_start_eq") or state.get("day_start_eq") or 0
        )
    except Exception:
        day_start_eq = 0.0

    state_by: dict[str, dict[str, Any]] = {}
    for st in list(state.get("open_legs") or []):
        if not isinstance(st, dict):
            continue
        inst = str(st.get("inst_id") or st.get("inst") or "").strip()
        if inst:
            state_by[inst] = st

    slots = max(1, int(max_slots or 8))
    default_margin = float(eq0) * 0.95 / float(slots)

    seed_open: list[dict[str, Any]] = []
    for p in live_pos:
        inst = str(p.get("inst") or "").strip()
        if not inst:
            continue
        st = state_by.get(inst) or {}
        entry = float(p.get("entry") or st.get("entry") or 0)
        if entry <= 0:
            continue
        entry_ts = _opened_ts_to_ms(
            st.get("opened_ts") or st.get("entry_ts") or 0,
            fallback_ms=now_ms,
        )
        # clamp: never seed with future entry
        if entry_ts > now_ms:
            entry_ts = now_ms
        try:
            margin = float(p.get("margin") or st.get("margin") or st.get("imr") or 0)
        except Exception:
            margin = 0.0
        if margin <= 0:
            margin = default_margin
        try:
            sz = float(p.get("sz") or st.get("sz") or 0)
        except Exception:
            sz = 0.0
        peak = float(st.get("peak_ret") or 0)
        seed_open.append(
            {
                "inst": inst,
                "side": str(p.get("side") or st.get("side") or "short").lower(),
                "entry": entry,
                "entry_ts": entry_ts,
                "margin": margin,
                "peak_ret": peak,
                "rank_ret": float(st.get("rank_ret") or 0),
                "sz": abs(sz),
            }
        )

    # Import live cools (ms)
    trail_cool: dict[str, int] = {}
    for inst, until in dict(state.get("trail_cool_until") or {}).items():
        ms = _unix_to_ms(until)
        if ms > now_ms:
            trail_cool[str(inst)] = ms
    sl_cool: dict[str, int] = {}
    for inst, until in dict(state.get("sl_inst_cool_until") or {}).items():
        ms = _unix_to_ms(until)
        if ms > now_ms:
            sl_cool[str(inst)] = ms
    consec_ms = _unix_to_ms(state.get("consec_sl_cool_until") or 0)
    if consec_ms <= now_ms:
        consec_ms = 0
    fills_ms = _unix_to_ms(state.get("fills_ok_after") or state.get("fills_ok_after_ts") or 0)
    if fills_ms <= now_ms:
        fills_ms = 0

    hedge_side = str(state.get("hedge_flow_side") or "").strip().lower()
    if hedge_side not in {"long", "short"}:
        hedge_side = ""
    seed_tight = bool(state.get("day_regime_tight"))

    return {
        "seed_open": seed_open,
        "seed_sl_cool_until": sl_cool,
        "seed_trail_cool_until": trail_cool,
        "seed_consec_sl_cool_until": consec_ms,
        "seed_fills_ok_after_ms": fills_ms,
        "seed_day_regime_tight": seed_tight,
        "seed_hedge_flow_side": hedge_side or None,
        "eq0": round(eq0, 6),
        "eq_live": eq_live_now,
        "upl_live": round(upl_now, 4),
        "day_start_eq": round(day_start_eq, 6) if day_start_eq > 0 else 0.0,
        "open_sz": {x["inst"]: x.get("sz") for x in seed_open},
        "seed_source": "live_now_positions",
        "eq0_src": eq0_src,
        "snap_path": "",
        "snap_eq": 0.0,
        "day_open_ms": _bj_day_open_ms(now_ms),
        "from_now": True,
    }


def _seed_from_day_open_snap(
    *,
    account: str,
    live_pos: list[dict[str, Any]],
    state: dict[str, Any],
    live: dict[str, Any],
    now_ms: int,
    max_slots: int = 8,
) -> dict[str, Any]:
    """Legacy: BT seed = BJ day-open live snap opens + day_start_eq."""
    day_open_ms = _bj_day_open_ms(now_ms)
    snap_path = _day_open_snap_path(account, now_ms)
    snap = _load_json(snap_path)
    snap_legs = list(snap.get("open_legs") or []) if snap else []

    live_by_inst = {
        str(p.get("inst") or ""): p for p in live_pos if p.get("inst")
    }
    try:
        day_start_eq = float(
            live.get("day_start_eq") or state.get("day_start_eq") or 0
        )
    except Exception:
        day_start_eq = 0.0
    try:
        snap_eq = float(snap.get("equity") or 0) if snap else 0.0
    except Exception:
        snap_eq = 0.0

    eq_live_now = float(live.get("equity") or 0)
    upl_now = sum(float(x.get("upl") or 0) for x in live_pos)
    if day_start_eq > 0:
        eq0 = day_start_eq
        eq0_src = "day_start_eq"
    elif snap_eq > 0:
        eq0 = snap_eq
        eq0_src = "snap_T00_equity"
    else:
        eq0 = eq_live_now - upl_now if eq_live_now > 0 else 500.0
        eq0_src = "live_now_realized_fallback"
    if eq0 <= 0:
        eq0 = max(100.0, eq_live_now or 500.0)

    slots = max(1, int(max_slots or 8))
    default_margin = float(eq0) * 0.95 / float(slots)

    seed_open: list[dict[str, Any]] = []
    if snap_legs:
        for st in snap_legs:
            if not isinstance(st, dict):
                continue
            inst = str(st.get("inst_id") or st.get("inst") or "").strip()
            if not inst:
                continue
            entry = float(st.get("entry") or st.get("entry_px") or 0)
            entry_ts = _opened_ts_to_ms(
                st.get("opened_ts") or st.get("entry_ts") or 0,
                fallback_ms=day_open_ms,
            )
            if entry_ts > day_open_ms:
                entry_ts = day_open_ms
            cur = live_by_inst.get(inst) or {}
            try:
                margin = float(
                    cur.get("margin")
                    or st.get("margin")
                    or st.get("imr")
                    or 0
                )
            except Exception:
                margin = 0.0
            if margin <= 0:
                margin = default_margin
            try:
                sz = float(st.get("sz") or cur.get("sz") or 0)
            except Exception:
                sz = 0.0
            if entry <= 0 or margin <= 0:
                continue
            seed_open.append(
                {
                    "inst": inst,
                    "side": str(st.get("side") or cur.get("side") or "short").lower(),
                    "entry": entry,
                    "entry_ts": entry_ts,
                    "margin": margin,
                    "peak_ret": 0.0,
                    "rank_ret": float(st.get("rank_ret") or 0),
                    "sz": abs(sz),
                }
            )
        seed_src = f"day_open_snap:{snap_path.name}"
    else:
        seed_src = "day_open_flat_no_snap" if not snap else "day_open_snap_empty"

    return {
        "seed_open": seed_open,
        "seed_sl_cool_until": {},
        "seed_trail_cool_until": {},
        "seed_consec_sl_cool_until": 0,
        "seed_fills_ok_after_ms": 0,
        "eq0": round(eq0, 6),
        "eq_live": eq_live_now,
        "upl_live": round(upl_now, 4),
        "day_start_eq": round(day_start_eq, 6) if day_start_eq > 0 else 0.0,
        "open_sz": {x["inst"]: x.get("sz") for x in seed_open},
        "seed_source": seed_src,
        "eq0_src": eq0_src,
        "snap_path": str(snap_path) if snap_path.exists() else "",
        "snap_eq": snap_eq,
        "day_open_ms": day_open_ms,
        "from_now": False,
    }


def _bj_day_open_ms(now_ms: int) -> int:
    """BJ calendar day 00:00 ms for ``now_ms``."""
    dt = datetime.fromtimestamp(int(now_ms) / 1000.0, tz=BJ)
    day0 = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(day0.timestamp() * 1000)


def _bt_book(
    maps: dict,
    *,
    hour_ts: int,
    now_ms: int,
    rec: dict[str, Any],
    seed: dict[str, Any],
    day_flow_sides: list[str],
    independent: bool = False,
    live_day_start_eq: float = 0.0,
) -> dict[str, Any]:
    """Run simulate_6slot for reconcile with **full A/C recommend stack**.

    independent=False (default, synced): from hour open → **asof** (lagged now),
    seed current live opens / equity / cool. ``RECON_SEED_DAY_OPEN=1`` → day-open path.
    independent=True: cold-start day→asof (no seed_open); eq0 prefers live
    day_start_eq then RECON_EQ0 then 500.
    """
    import retest_F_live_now as bt
    import retest_live_6slot_anytime as a6
    from bt_intrabar import IntraBarResolver

    lc = rec.get('live_cfg') if isinstance(rec.get('live_cfg'), dict) else {}
    gates = rec.get('gates') if isinstance(rec.get('gates'), dict) else {}
    deny_on = bool(
        (rec.get('deny_skip') or {}).get('enabled')
        if isinstance(rec.get('deny_skip'), dict)
        and 'enabled' in (rec.get('deny_skip') or {})
        else rec.get('deny_skip_enabled', False)
    )
    deny: set[str] = set()
    if deny_on:
        name = str(rec.get('deny_file') or 'deny_useless_like.json')
        raw = _load_json(ROOT / 'runs' / name)
        for x in raw.get('instruments') or []:
            if str(x).strip():
                deny.add(str(x).strip())
        for b in raw.get('bases') or []:
            b = str(b).strip().upper()
            if b and '-' not in b:
                deny.add(f'{b}-USDT-SWAP')

    min_abs = _gate_f(gates, "min_abs_ret", 0.05)
    # 0.0 = no upper band (old-path / recommend A·C). Do NOT use `or 0.30`.
    max_abs = _gate_f(gates, "max_abs_ret", 0.0)
    min_vol = _gate_f(gates, "min_vol", 20e6)
    min_disp = _gate_f(gates, "min_disp", 0.08)
    bt.TOP_N = int(lc.get('top_n') or rec.get('top_n') or 5)
    bt.GATES = dict(bt.GATES)
    bt.GATES.update(
        min_abs_ret=min_abs,
        max_abs_ret=max_abs,
        min_vol=min_vol,
        min_disp=min_disp,
    )

    lever = float(lc.get('lever') or rec.get('lever') or bt.LEVER)
    sl = float(lc.get('sl') or rec.get('sl') or 0.10)
    tp = float(lc.get('tp') or rec.get('tp') or 0.0)
    max_slots = int(lc.get('max_slots') or rec.get('max_slots') or 8)
    rank_h = int(lc.get('board_rank_h') or rec.get('board_rank_h') or 6)
    trail_arm = float(lc.get('trail_arm') or rec.get('trail_arm') or 0.03)
    trail_gap = float(lc.get('trail_gap') or rec.get('trail_gap') or 0.005)
    trail_cool = float(lc.get('trail_cool_h') or rec.get('trail_cool_h') or 4.0)
    min_age = float(rec.get('min_list_age_days') or 0.0)
    if isinstance(rec.get('min_list_age'), dict):
        if not bool((rec.get('min_list_age') or {}).get('enabled', True)):
            min_age = 0.0
        else:
            min_age = float((rec.get('min_list_age') or {}).get('days') or min_age)

    # now_ms here is already the lagged asof from caller.
    t1 = max(int(now_ms) + 1, int(hour_ts) + 1)
    day_open_ms = _bj_day_open_ms(now_ms)
    from_now = bool(seed.get('from_now')) and not independent
    day_open_env = str(os.getenv('RECON_SEED_DAY_OPEN') or '').strip().lower() in {
        '1', 'true', 'yes',
    }
    resume_ms = 0
    try:
        resume_ms = int(seed.get("resume_ms") or 0)
    except Exception:
        resume_ms = 0
    continue_indep = bool(independent) and bool(seed.get("recon_continue")) and resume_ms > 0

    if continue_indep:
        # Incremental: hour_floor(resume) → asof; skip path before resume via resume_ms.
        sim_t0 = (int(resume_ms) // HOUR_MS) * HOUR_MS
        if sim_t0 < int(day_open_ms):
            sim_t0 = int(day_open_ms)
        stamps = list(range(int(sim_t0), int(hour_ts) + 1, HOUR_MS))
    elif independent or day_open_env or not from_now:
        sim_t0 = int(day_open_ms)
        stamps = list(range(sim_t0, int(hour_ts) + 1, HOUR_MS))
    else:
        # from asof: only asof-hour bar → asof
        sim_t0 = int(hour_ts)
        stamps = [int(hour_ts)]
    if not stamps:
        stamps = [int(hour_ts)]
    # Historical window (Sep replay). Live loop leaves this unset → still day-open→asof.
    raw_win = str(os.getenv("RECON_SIM_T0_MS") or "").strip()
    if raw_win:
        try:
            win_t0 = int(raw_win)
        except Exception:
            win_t0 = 0
        if win_t0 > 0:
            sim_t0 = min(int(win_t0), int(hour_ts))
            stamps = list(range(int(sim_t0), int(hour_ts) + 1, HOUR_MS)) or [int(hour_ts)]
            print(
                f"RECON window t0={sim_t0} hour_ts={int(hour_ts)} stamps={len(stamps)}",
                flush=True,
            )
    keep_from = sim_t0 - bt.DAY_MS

    if continue_indep:
        eq0 = float(seed.get("eq0") or 0)
        if eq0 <= 0:
            eq0 = 500.0
        seed_open = list(seed.get("seed_open") or []) or None
        trail_cool_seed = dict(seed.get("seed_trail_cool_until") or {})
        sl_cool_seed = dict(seed.get("seed_sl_cool_until") or {})
        for cool_map in (trail_cool_seed, sl_cool_seed):
            for inst, until in list(cool_map.items()):
                if int(until) > int(now_ms):
                    cool_map[inst] = max(int(until), int(now_ms) + 1)
        consec_seed = int(seed.get("seed_consec_sl_cool_until") or 0)
        fills_seed = int(seed.get("seed_fills_ok_after_ms") or 0)
        seed_tight = seed.get("seed_day_regime_tight")
        seed_hedge = seed.get("seed_hedge_flow_side")
        mode = (
            "independent_d_baseline_resume_to_asof"
            if _b(rec, lc, "bj01_rev_entry", False)
            else "independent_resume_to_asof"
        )
    elif independent:
        # D/A 基线独立对账：默认 seed_equity（台账 500），不用实盘日初权益缩仓。
        # 若要对齐实盘仓位规模再设 RECON_USE_LIVE_DAY_EQ=1 或 RECON_EQ0=…
        use_live_eq = str(os.getenv("RECON_USE_LIVE_DAY_EQ") or "").strip().lower() in {
            "1", "true", "yes", "on",
        }
        eq0 = float(live_day_start_eq or 0) if use_live_eq else 0.0
        if eq0 <= 0:
            eq0 = float(os.getenv("RECON_EQ0") or 0)
        if eq0 <= 0:
            try:
                eq0 = float(rec.get("seed_equity") or lc.get("seed_equity") or 0)
            except Exception:
                eq0 = 0.0
        if eq0 <= 0:
            eq0 = 500.0
        seed_open = None
        trail_cool_seed: dict[str, int] = {}
        sl_cool_seed: dict[str, int] = {}
        consec_seed = 0
        fills_seed = 0
        seed_tight = None
        seed_hedge = None
        mode = (
            "independent_d_baseline_day_to_asof"
            if _b(rec, lc, "bj01_rev_entry", False)
            else "independent_full_ac_day_to_asof"
        )
    else:
        eq0 = float(seed.get('eq0') or live_day_start_eq or 0)
        if eq0 <= 0:
            eq0 = float(os.getenv('RECON_EQ0') or 500.0)
        seed_open = list(seed.get('seed_open') or []) or None
        trail_cool_seed = dict(seed.get('seed_trail_cool_until') or {})
        sl_cool_seed = dict(seed.get('seed_sl_cool_until') or {})
        for cool_map in (trail_cool_seed, sl_cool_seed):
            for inst, until in list(cool_map.items()):
                if int(until) > int(now_ms):
                    cool_map[inst] = max(int(until), int(now_ms) + 1)
        consec_seed = int(seed.get('seed_consec_sl_cool_until') or 0)
        fills_seed = int(seed.get('seed_fills_ok_after_ms') or 0)
        seed_tight = seed.get('seed_day_regime_tight')
        seed_hedge = seed.get('seed_hedge_flow_side')
        mode = (
            'synced_full_ac_to_asof'
            if from_now and not day_open_env
            else 'synced_full_ac_day_open_seed'
        )

    # D 打板基线：持仓门控 1m（与台账 BT_HOLD_GATE=1m 一致）
    if _b(rec, lc, "bj01_rev_entry", False):
        os.environ.setdefault("BT_HOLD_GATE", "1m")

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_from, http_workers=2)
    t0 = time.time()
    stack_kw = _full_ac_stack_kwargs(rec)
    if stack_kw.get("bj01_rev_entry"):
        print(
            "RECON stack "
            f"thin={stack_kw.get('bj01_thin_mode')} "
            f"sm={stack_kw.get('shallow_mae_thr')}/"
            f"{stack_kw.get('shallow_mae_peak_cap')}/"
            f"L={int(bool(stack_kw.get('shallow_mae_long_only')))} "
            f"dd6={stack_kw.get('skip_dd_6h')}/{stack_kw.get('skip_dd_6h_long')} "
            f"hold={stack_kw.get('div_exit_min_hold_sec')} "
            f"blag={stack_kw.get('entry_btc_lag_skip')}/{stack_kw.get('entry_btc_lag_min')} "
            f"carry={int(bool(stack_kw.get('flat_bj_carry_1h')))} "
            f"h1div={int(bool(stack_kw.get('bj01_skip_h1_after_h0_long_div')))}",
            flush=True,
        )
    # skip_major_up comes from recommend via stack_kw (A/C old path = 0.0 either).
    # Do NOT rewrite 0 → 0.015 (that was pre-parity reclaim thr leak).

    # Small live books (e.g. D ~180–190U) must still enter; default MIN_EQ=200
    # would make independent BT n_enter=0 and fake "only_live" mismatches.
    try:
        min_eq_floor = float(os.getenv("RECON_MIN_EQ") or 0)
    except Exception:
        min_eq_floor = 0.0
    if min_eq_floor <= 0:
        min_eq_floor = max(50.0, min(float(bt.MIN_EQ or 200), float(eq0) * 0.5))
    _prev_min_eq = float(getattr(bt, "MIN_EQ", 200) or 200)
    bt.MIN_EQ = float(min_eq_floor)

    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=deny,
        cool=False,
        t0=int(sim_t0),
        t1=int(t1),
        tp=tp,
        sl=sl,
        lever=lever,
        max_slots=max_slots,
        max_hold_h=int(
            lc['max_hold_h']
            if lc.get('max_hold_h') is not None
            else rec['max_hold_h']
            if rec.get('max_hold_h') is not None
            else 0
        ),
        sl_cool_h=float(_rec_get(rec, lc, 'sl_cool_h', 1.0) or 1.0),
        sl_cool_bj_day=True,
        tp_reentry='immediate',
        entry_window_sec=0,
        entry_block_last_sec=int(
            lc.get('entry_block_last_sec')
            or rec.get('entry_block_last_sec')
            or 480
        ),
        poll_sec=float(stack_kw.get("poll_sec") or lc.get("poll_sec") or rec.get("poll_sec") or 30),
        intrabar=ib,
        eq0=eq0,
        seed_open=seed_open,
        seed_sl_cool_until=sl_cool_seed or None,
        seed_trail_cool_until=trail_cool_seed or None,
        seed_consec_sl_cool_until=consec_seed,
        seed_fills_ok_after_ms=fills_seed,
        seed_day_regime_tight=seed_tight,
        seed_hedge_flow_side=seed_hedge,
        resume_ms=int(resume_ms) if continue_indep and resume_ms > 0 else None,
        major_up_ref='day_open',
        board_rank_h=rank_h,
        trail_arm=trail_arm,
        trail_gap=trail_gap,
        trail_sl_init=0.0,
        trail_cool_h=trail_cool,
        min_list_age_days=min_age,
        stop_at_min_eq=False,
        eod_flat=str(os.getenv("RECON_EOD_FLAT") or "").strip().lower()
        in {"1", "true", "yes"},
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl) * lever,
        daily_reset_cool=True,
        daily_loss_cross_day=False,
        daily_loss_on_trigger='block',
        keep_trades=str(os.getenv("RECON_KEEP_TRADES") or "1").strip().lower()
        not in {"0", "false", "no"},
    )
    # D 基线细轨：majors_maps 非空才走 1m 日开/脱钩/盯市（与台账过夜同）。
    if _b(rec, lc, "bj01_rev_entry", False):
        kw["majors_maps"] = {
            "BTC-USDT-SWAP": {},
            "ETH-USDT-SWAP": {},
            "SOL-USDT-SWAP": {},
        }
        kw["majors_maps_bar_ms"] = 60_000
    daily_path = str(os.getenv("RECON_DAILY_PATH") or "").strip()
    if daily_path:
        kw["daily_path"] = daily_path
        kw["daily_print_tag"] = str(os.getenv("RECON_DAILY_TAG") or "recon")
    kw.update(stack_kw)
    # Old-path lock: never unlock flip-long via seed side=long mid-bar unless live
    # already sticky (synced only). Independent cold-start leaves seed unset.
    kw['force_entry_short'] = False
    try:
        r = a6.simulate_6slot(**kw)
    finally:
        bt.MIN_EQ = _prev_min_eq
    try:
        ib.drop_cache()
    except Exception:
        pass

    open_end = list(r.get('open_legs_end') or [])
    book = []
    for L in open_end:
        book.append(
            {
                'inst': str(L.get('inst') or ''),
                'side': str(L.get('side') or 'short'),
                'entry': float(L.get('entry_px') or L.get('entry') or 0),
                'mark': float(L.get('last_px') or 0),
                'upl': float(L.get('u_pnl') or 0),
                'margin': float(L.get('margin') or 0),
                'sz': float(L.get('sz') or 0),
                'entry_ts': int(L.get('entry_ts') or 0),
                'rank_ret': float(L.get('rank_ret') or 0),
                'peak_ret': float(L.get('peak_ret') or 0),
                'peak_ts': int(L.get('peak_ts') or 0),
            }
        )
    book.sort(key=lambda x: x['inst'])
    return {
        'sec': round(time.time() - t0, 1),
        'eq0': eq0,
        't0_ms': int(sim_t0),
        't1_ms': int(t1),
        'hour_ts': int(hour_ts),
        'now_ms': int(now_ms),
        'resume_ms': int(resume_ms) if continue_indep else 0,
        'n_hours': len(stamps),
        'equity_end': r.get('equity_end'),
        'equity_end_mtm': r.get('equity_end_mtm'),
        'equity_end_realized': r.get('equity_end_realized'),
        'n_enter': r.get('n_enter'),
        'n_trail': r.get('n_trail'),
        'n_sl': r.get('n_sl'),
        'n_skip_trail_cool': r.get('n_skip_trail_cool'),
        'n_skip_div_entry': r.get('n_skip_div_entry'),
        'n_skip_regime_tight': r.get('n_skip_regime_tight'),
        'n_open': len(book),
        'day_flow_sides': day_flow_sides,
        'seed_n': len(seed_open or []),
        'seed_trail_cool_n': len(trail_cool_seed),
        'seed_sl_cool_n': len(sl_cool_seed),
        'seed_day_regime_tight': seed_tight,
        'seed_hedge_flow_side': seed_hedge,
        'open': book,
        'open_insts': [x['inst'] for x in book],
        'mode': mode,
        'independent': bool(independent),
        'sl_cool_until_end': dict(r.get('sl_cool_until_end') or {}),
        'trail_cool_until_end': dict(r.get('trail_cool_until_end') or {}),
        'fills_ok_after_ms_end': int(r.get('fills_ok_after_ms_end') or 0),
        'consec_sl_cool_until_end': int(r.get('consec_sl_cool_until_end') or 0),
        'day_regime_tight_end': r.get('day_regime_tight_end'),
        'hedge_flow_side_end': r.get('hedge_flow_side_end'),
        'stack': (
            'd_bj01_baseline'
            if _b(rec, lc, 'bj01_rev_entry', False)
            else 'full_ac_recommend'
        ),
        'hold_gate': str(os.getenv('BT_HOLD_GATE') or ''),
        'live_eq_synced': float(seed.get('eq_live') or 0),
        'live_upl_synced': float(seed.get('upl_live') or 0),
        'seed_source': seed.get('seed_source'),
        'eq0_src': seed.get('eq0_src'),
        'seed_opens': [x.get('inst') for x in (seed_open or [])],
        'day_start_eq': seed.get('day_start_eq'),
    }


def _bt_synced_book(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias → ``_bt_book`` (default synced full-AC)."""
    kwargs.setdefault("independent", False)
    return _bt_book(*args, **kwargs)


def _compare_books(
    live_pos: list[dict[str, Any]],
    bt_book: dict[str, Any],
    *,
    upl_tol: float = 3.0,
    live_cool: dict[str, str] | None = None,
    independent: bool = True,
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Compare live vs BT. Independent: BT is authority (inst+side);
    sz/upl are notes when eq0/path differ. Seeded mode also checks sz.
    """
    mismatches: list[str] = []
    notes: list[str] = []
    cool = dict(live_cool or {})
    live_map = {x["inst"]: x for x in live_pos}
    bt_map = {x["inst"]: x for x in (bt_book.get("open") or [])}
    live_set = set(live_map)
    bt_set = set(bt_map)
    only_live = sorted(live_set - bt_set)
    only_bt = sorted(bt_set - live_set)
    both = sorted(live_set & bt_set)

    if only_live:
        mismatches.append(
            "open only_live=" + ",".join(i.split("-")[0] for i in only_live)
        )
    only_bt_real = []
    for inst in only_bt:
        why = cool.get(inst)
        # Independent BT is ground truth: live cool does not excuse missing BT legs.
        if why and not independent:
            notes.append(
                f"open only_bt={inst.split('-')[0]} expected: live {why} "
                f"(synced cool should block; if seen, check t1/now)"
            )
        elif why and independent:
            mismatches.append(
                f"open only_bt={inst.split('-')[0]} (live {why}; BT still holds)"
            )
        else:
            only_bt_real.append(inst)
    if only_bt_real:
        mismatches.append(
            "open only_bt=" + ",".join(i.split("-")[0] for i in only_bt_real)
        )
    if not only_live and not only_bt and not any(
        "only_bt=" in m for m in mismatches
    ):
        notes.append(f"open_set match n={len(both)}")

    rows: list[dict[str, Any]] = []
    for inst in sorted(live_set | bt_set):
        lv = live_map.get(inst)
        bv = bt_map.get(inst)
        row: dict[str, Any] = {
            "inst": inst,
            "sym": inst.split("-")[0],
            "in_live": bool(lv),
            "in_bt": bool(bv),
            "live_cool": cool.get(inst),
        }
        if lv:
            row.update(
                {
                    "live_side": lv.get("side"),
                    "live_entry": lv.get("entry"),
                    "live_mark": lv.get("mark"),
                    "live_upl": lv.get("upl"),
                    "live_upl_pct": lv.get("upl_pct"),
                    "live_margin": lv.get("margin"),
                    "live_sz": lv.get("sz"),
                }
            )
        if bv:
            row.update(
                {
                    "bt_side": bv.get("side"),
                    "bt_entry": bv.get("entry"),
                    "bt_mark": bv.get("mark"),
                    "bt_upl": round(float(bv.get("upl") or 0), 4),
                    "bt_margin": bv.get("margin"),
                    "bt_sz": bv.get("sz"),
                }
            )
        if lv and bv:
            if str(lv.get("side")) != str(bv.get("side")):
                mismatches.append(
                    f"{row['sym']} side live={lv.get('side')} bt={bv.get('side')}"
                )
            du = float(lv.get("upl") or 0) - float(bv.get("upl") or 0)
            row["upl_diff"] = round(du, 4)
            if abs(du) > upl_tol:
                notes.append(
                    f"{row['sym']} upl live={lv.get('upl')} bt={bv.get('upl')} "
                    f"diff={du:+.2f} (tol={upl_tol})"
                )
            le = float(lv.get("entry") or 0)
            be = float(bv.get("entry") or 0)
            if le > 0 and be > 0:
                row["entry_diff_pct"] = round((le / be - 1.0) * 100.0, 3)
            ls = float(lv.get("sz") or 0)
            bs = float(bv.get("sz") or 0)
            row["sz_diff"] = round(ls - bs, 4)
            if ls > 0 and bs > 0 and abs(ls - bs) > 1e-6:
                if independent:
                    notes.append(
                        f"{row['sym']} sz live={ls:g} bt={bs:g} (indep eq0 note)"
                    )
                else:
                    mismatches.append(
                        f"{row['sym']} sz live={ls:g} bt={bs:g}"
                    )
            elif ls > 0 and bs <= 0:
                notes.append(f"{row['sym']} sz live={ls:g} bt=missing")
            elif bs > 0 and ls <= 0:
                notes.append(f"{row['sym']} sz bt={bs:g} live=missing")
        rows.append(row)

    live_upl = round(sum(float(x.get("upl") or 0) for x in live_pos), 4)
    bt_upl = round(
        sum(float(x.get("upl") or 0) for x in (bt_book.get("open") or [])), 4
    )
    notes.append(f"upl_sum live={live_upl} bt={bt_upl} diff={live_upl - bt_upl:+.2f}")
    return mismatches, notes, rows


def _live_cool_map(state: dict[str, Any]) -> dict[str, str]:
    """inst → cool reason still active now."""
    now = time.time()
    out: dict[str, str] = {}
    for inst, until in dict(state.get("sl_inst_cool_until") or {}).items():
        try:
            if float(until) > now:
                out[str(inst)] = "sl_inst_cool"
        except Exception:
            pass
    for inst, until in dict(state.get("trail_cool_until") or {}).items():
        try:
            if float(until) > now:
                out[str(inst)] = out.get(str(inst)) or "trail_cool"
        except Exception:
            pass
    return out


def _tip_1m_for_insts(insts: list[str], *, tip_limit: int = 180) -> None:
    if not insts:
        return
    try:
        from okxuai.history import ensure_candles
    except Exception:
        return
    for inst in insts:
        try:
            ensure_candles(
                inst, "1m", limit=tip_limit + 20, tip_limit=tip_limit, refresh_tip=True
            )
        except Exception as e:
            print(f"tip 1m fail {inst}: {e}", flush=True)


def main(
    *,
    maps: dict[str, Any] | None = None,
    light_tip: bool = False,
    book: str = "",
    account: str = "",
    independent: bool = True,
) -> int:
    global REC_NAME, TARGET_ACCOUNT, TARGET_BOOK
    FLOW.mkdir(parents=True, exist_ok=True)
    wall_now = datetime.now(tz=BJ)
    lag_sec = _recon_lag_sec()
    now = wall_now - timedelta(seconds=lag_sec) if lag_sec > 0 else wall_now
    b = (book or TARGET_BOOK or "").strip().upper()
    if b in BOOK_REC:
        TARGET_BOOK = b
        REC_NAME = BOOK_REC[b]
    elif not b:
        TARGET_BOOK = "A"
        REC_NAME = BOOK_REC["A"]
    if account:
        TARGET_ACCOUNT = account.strip()
        ib = _infer_book(TARGET_ACCOUNT)
        if ib in BOOK_REC:
            TARGET_BOOK = ib
            REC_NAME = BOOK_REC[ib]
    aid, latest_p, state_p = _find_live_latest(
        TARGET_ACCOUNT, TARGET_BOOK if TARGET_BOOK in BOOK_IDS else ""
    )
    live = _load_json(latest_p)
    state = _load_json(state_p)
    rec = _load_json(ROOT / "runs" / REC_NAME)

    mismatches: list[str] = []
    notes: list[str] = []
    wall0 = time.time()
    notes.append(f"recon book={TARGET_BOOK or '?'} rec={REC_NAME} account={aid}")
    notes.append(
        f"asof lag={lag_sec:.0f}s wall={wall_now.strftime('%Y-%m-%d %H:%M:%S')} "
        f"asof={now.strftime('%Y-%m-%d %H:%M:%S')}"
    )

    rec_path = str(live.get("recommend") or "")
    if REC_NAME not in rec_path.replace("\\", "/") and rec_path:
        mismatches.append(
            f"live recommend mismatch want={REC_NAME} got={rec_path}"
        )
    elif not rec_path and TARGET_BOOK in BOOK_IDS:
        notes.append("live recommend empty (new account?)")
    tp = live.get("tp_pct")
    if tp is None:
        tp = rec.get("tp")
    try:
        if float(tp or 0) > 1e-12:
            mismatches.append(f"live tp_pct={tp} expected 0 (trail)")
    except Exception:
        mismatches.append(f"live tp_pct unreadable: {tp}")

    age_sec = time.time() - latest_p.stat().st_mtime if latest_p.exists() else 1e9
    if age_sec > 180:
        mismatches.append(f"live latest stale age={age_sec:.0f}s path={latest_p}")

    try:
        bt_side = _bt_day_flow_and_major(now, maps=maps)
        maps = bt_side.pop("_maps", maps)
        bt_side.pop("_maps_owned", None)
        if maps is not None:
            maps = _ensure_maps_asof_hour(maps, now)
    except Exception as e:
        mismatches.append(f"BT shadow failed: {e}")
        bt_side = {"error": str(e)}
        maps = maps

    if bool(independent):
        notes.append(
            f"mode=independent baseline eq0=seed_equity "
            f"(not live-seeded; book={TARGET_BOOK})"
        )

    legs = list(live.get("legs") or state.get("open_legs") or [])
    live_sides = sorted(
        {
            str(x.get("side") or "short").lower()
            for x in legs
            if isinstance(x, dict) and (x.get("inst_id") or x.get("inst"))
        }
    )
    expect_sides = list(bt_side.get("day_flow_sides") or [])
    if legs and expect_sides:
        bad = [s for s in live_sides if s not in expect_sides]
        if bad and not (
            bt_side.get("major_up") and "short" in bad and "long" in expect_sides
        ):
            if live_sides and all(s not in expect_sides for s in live_sides):
                mismatches.append(
                    f"open sides {live_sides} vs day_flow jobs {expect_sides} "
                    f"(btc_prior={bt_side.get('btc_prior_day_ret')})"
                )
            else:
                notes.append(
                    f"mixed sides live={live_sides} jobs={expect_sides} (may be mid-flip)"
                )

    if bt_side.get("major_up") and any(
        str(x.get("side") or "") == "short" for x in legs if isinstance(x, dict)
    ):
        action = str(live.get("action") or "")
        if action not in {"wait_refill", "wait_freeze", "major_up_flat"} and age_sec < 120:
            notes.append(
                f"major_up=True but shorts still open action={action}"
            )

    n_armed = sum(1 for x in legs if isinstance(x, dict) and x.get("trail_armed"))
    if legs and float(rec.get("trail_arm") or (rec.get("live_cfg") or {}).get("trail_arm") or 0) > 0:
        notes.append(f"state_legs={len(legs)} trail_armed={n_armed}")

    fills_ok = float(state.get("fills_ok_after") or 0)
    if fills_ok > time.time():
        notes.append(f"fills_ok_after in {fills_ok - time.time():.0f}s")

    action = str(live.get("action") or "")
    if action in {"", "init"} and age_sec < 60:
        notes.append("live still initializing")

    if action == "skip" and "no_qualified" in str(live.get("reason") or ""):
        bf = live.get("board_freeze") if isinstance(live.get("board_freeze"), dict) else {}
        rets = bf.get("rets") if isinstance(bf.get("rets"), dict) else {}
        min_abs = 0.05
        max_abs = 0.0
        try:
            g = rec.get("gates") or {}
            min_abs = _gate_f(g, "min_abs_ret", 0.05)
            max_abs = _gate_f(g, "max_abs_ret", 0.0)
        except Exception:
            pass
        cool_map = _live_cool_map(state)

        def _gate_ok(v: float) -> bool:
            a = abs(float(v))
            if a + 1e-15 < min_abs:
                return False
            # max_abs<=0 → no upper cap (old-path recommend)
            if max_abs > 1e-15 and a - 1e-15 > max_abs:
                return False
            return True

        losers = [
            (k, float(v))
            for k, v in rets.items()
            if v is not None and float(v) < 0 and _gate_ok(float(v)) and k not in cool_map
        ]
        gainers = [
            (k, float(v))
            for k, v in rets.items()
            if v is not None and float(v) > 0 and _gate_ok(float(v)) and k not in cool_map
        ]
        cooled_hit = [
            (k, float(v), cool_map[k])
            for k, v in rets.items()
            if k in cool_map and v is not None and _gate_ok(float(v))
        ]
        over_abs = [
            (k, float(v))
            for k, v in rets.items()
            if max_abs > 1e-15
            and v is not None
            and abs(float(v)) - 1e-15 > max_abs
        ]
        expect = list(bt_side.get("day_flow_sides") or [])
        if cooled_hit:
            notes.append(
                "no_qualified: gate candidates in cool "
                + ",".join(f"{k.split('-')[0]}:{why}" for k, _, why in cooled_hit[:4])
            )
        if over_abs:
            notes.append(
                f"no_qualified: {len(over_abs)} over max_abs={max_abs*100:.0f}% "
                f"e.g. {[(k.split('-')[0], round(v, 4)) for k, v in over_abs[:3]]}"
            )
        abs_band = (
            f"|r|>={min_abs*100:.0f}% (no max)"
            if max_abs <= 1e-15
            else f"{min_abs*100:.0f}%<=|r|<={max_abs*100:.0f}%"
        )
        if "short" in expect and losers:
            mismatches.append(
                f"no_qualified but freeze has {len(losers)} losers "
                f"{abs_band} e.g. {losers[:3]}"
            )
        elif "long" in expect and gainers:
            mismatches.append(
                f"no_qualified but freeze has {len(gainers)} gainers "
                f"{abs_band} e.g. {gainers[:3]}"
            )
        elif not cooled_hit and not over_abs:
            worst = min((float(v) for v in rets.values() if v is not None), default=0.0)
            notes.append(
                f"no_qualified expected: worst ret={worst*100:.2f}% "
                f"outside {abs_band}"
            )
        elif not losers and not gainers:
            notes.append(
                f"no_qualified expected: no freeze names in {abs_band}"
            )

    # --- open book + PnL ---
    live_pos: list[dict[str, Any]] = []
    bt_book: dict[str, Any] = {}
    book_rows: list[dict[str, Any]] = []
    try:
        live_pos = _live_exchange_positions(aid)
        notes.append(f"live_exchange_pos n={len(live_pos)}")
    except Exception as e:
        notes.append(f"live positions fetch failed: {e}")
        live_pos = []
    if not live_pos and legs:
        try:
            live_pos = _live_positions_from_state(
                legs, lever=float((rec.get("live_cfg") or {}).get("lever") or rec.get("lever") or 5)
            )
            notes.append(f"live_pos fallback state+ticker n={len(live_pos)}")
        except Exception as e:
            mismatches.append(f"live pos fallback failed: {e}")

    eq_live = float(live.get("equity") or 0)
    upl_live = sum(float(x.get("upl") or 0) for x in live_pos)
    now_ms = int(now.timestamp() * 1000)
    max_slots_seed = int(
        (rec.get("live_cfg") or {}).get("max_slots")
        or rec.get("max_slots")
        or 8
    )
    day_key = now.astimezone(BJ).strftime("%Y-%m-%d")
    indep_ckpt: dict[str, Any] | None = None
    prev_cum_enter = 0
    if independent:
        indep_ckpt = _load_indep_ckpt(TARGET_BOOK, day_key=day_key, asof_ms=now_ms)
        if indep_ckpt:
            seed = _seed_from_indep_ckpt(indep_ckpt, asof_ms=now_ms)
            prev_cum_enter = int(seed.get("ckpt_n_enter_cum") or 0)
            notes.append(
                f"indep CONTINUE from ckpt asof={indep_ckpt.get('asof_bj')} "
                f"eq0={seed.get('eq0')} open={len(seed.get('seed_open') or [])} "
                f"opens={[str(x.get('inst') or '').split('-')[0] for x in (seed.get('seed_open') or [])]}"
            )
        else:
            seed = _seed_from_live(
                account=aid,
                live_pos=live_pos,
                state=state,
                live=live,
                now_ms=now_ms,
                max_slots=max_slots_seed,
            )
            # Independent cold: ignore live opens (handled inside _bt_book).
            notes.append(
                f"indep COLD day→asof (no ckpt or new BJ day) "
                f"seed_src={seed.get('seed_source')}"
            )
    else:
        seed = _seed_from_live(
            account=aid,
            live_pos=live_pos,
            state=state,
            live=live,
            now_ms=now_ms,
            max_slots=max_slots_seed,
        )
    if not (independent and indep_ckpt):
        notes.append(
            f"seed src={seed.get('seed_source')} eq0={seed.get('eq0')} "
            f"eq0_src={seed.get('eq0_src')} day_start_eq={seed.get('day_start_eq')} "
            f"open={len(seed.get('seed_open') or [])} "
            f"opens={[str(x.get('inst') or '').split('-')[0] for x in (seed.get('seed_open') or [])]} "
            f"tight={seed.get('seed_day_regime_tight')} "
            f"hedge={seed.get('seed_hedge_flow_side')} "
            f"(live_now_eq={seed.get('eq_live')} upl={seed.get('upl_live')})"
        )

    if maps is not None and bt_side.get("hour_ts"):
        try:
            # Tip 1m only for open legs + cool (not freeze TopN — that blew up wall time).
            tip_insts: list[str] = []
            tip_insts.extend(
                str(x.get("inst_id") or x.get("inst") or "")
                for x in legs
                if isinstance(x, dict)
            )
            tip_insts.extend(x["inst"] for x in live_pos if x.get("inst"))
            tip_insts.extend((seed.get("seed_trail_cool_until") or {}).keys())
            tip_insts.extend((seed.get("seed_sl_cool_until") or {}).keys())
            if not light_tip:
                bf = (
                    live.get("board_freeze")
                    if isinstance(live.get("board_freeze"), dict)
                    else {}
                )
                tip_insts.extend(list((bf.get("rets") or {}).keys())[:8])
            tip_insts = [i for i in dict.fromkeys(tip_insts) if i]
            _tip_1m_for_insts(tip_insts, tip_limit=120 if light_tip else 180)
            bt_book = _bt_book(
                maps,
                hour_ts=int(bt_side["hour_ts"]),
                now_ms=now_ms,
                rec=rec,
                seed=seed,
                day_flow_sides=expect_sides,
                independent=bool(independent),
                live_day_start_eq=float(seed.get("day_start_eq") or 0),
            )
            notes.append(
                f"bt_book mode={bt_book.get('mode')} stack={bt_book.get('stack')} "
                f"sec={bt_book.get('sec')} open={bt_book.get('n_open')} "
                f"enter={bt_book.get('n_enter')} hours={bt_book.get('n_hours')} "
                f"eq0={bt_book.get('eq0')} live_eq={bt_book.get('live_eq_synced')} "
                f"live_upl={bt_book.get('live_upl_synced')} "
                f"skip_trail_cool={bt_book.get('n_skip_trail_cool')} "
                f"skip_div={bt_book.get('n_skip_div_entry')} "
                f"skip_tight={bt_book.get('n_skip_regime_tight')} "
                f"resume_ms={bt_book.get('resume_ms') or 0}"
            )
            notes.append(f"wall_sec={round(time.time() - wall0, 1)} light_tip={light_tip}")
            if independent and not bt_book.get("error"):
                try:
                    _save_indep_ckpt(
                        TARGET_BOOK,
                        day_key=day_key,
                        asof_ms=now_ms,
                        bt_book=bt_book,
                        prev_cum_enter=prev_cum_enter,
                    )
                    notes.append(
                        f"indep ckpt saved asof={now.strftime('%Y-%m-%d %H:%M:%S')} "
                        f"path={_ckpt_path(TARGET_BOOK).name}"
                    )
                except Exception as e:
                    notes.append(f"indep ckpt save failed: {e!r}")
        except Exception as e:
            mismatches.append(f"BT book failed: {e}")
            bt_book = {"error": str(e)}
    else:
        notes.append("skip BT book (no maps)")

    freeze_parity: dict[str, Any] = {}
    if maps is not None:
        try:
            freeze_parity = _freeze_parity(
                live=live, maps=maps, rec=rec, asof=now
            )
            if freeze_parity.get("note"):
                notes.append(str(freeze_parity["note"]))
            # Hard fail only when entry TopN (after gate) diverges — set-size tip
            # drift is noted but does not FAIL the recon alone.
            if freeze_parity.get("live_n", 0) > 0 and freeze_parity.get("want_kind") == "1h":
                if not freeze_parity.get("short_top_eq") or not freeze_parity.get(
                    "long_top_eq"
                ):
                    mismatches.append(
                        "freeze_parity TOP "
                        + f"short_eq={freeze_parity.get('short_top_eq')} "
                        + f"long_eq={freeze_parity.get('long_top_eq')} "
                        + f"live_short={freeze_parity.get('short_top_live')} "
                        + f"bt_short={freeze_parity.get('short_top_bt')} "
                        + f"live_long={freeze_parity.get('long_top_live')} "
                        + f"bt_long={freeze_parity.get('long_top_bt')}"
                    )
        except Exception as e:
            notes.append(f"freeze_parity failed: {e!r}")
            freeze_parity = {"ok": False, "note": f"failed: {e!r}"}
    else:
        notes.append("freeze_parity skipped (no maps)")

    cool_map = _live_cool_map(state)
    if cool_map:
        notes.append(
            "live_cool "
            + ",".join(f"{k.split('-')[0]}:{v}" for k, v in list(cool_map.items())[:6])
        )

    if live_pos is not None and bt_book.get("open") is not None:
        # Revalue BT open book at live marks (same clock) so upl diff ≠ stale 1H mark.
        live_mark = {x["inst"]: float(x.get("mark") or 0) for x in live_pos}
        lever = float((rec.get("live_cfg") or {}).get("lever") or rec.get("lever") or 5)
        for b in bt_book.get("open") or []:
            m = float(live_mark.get(b["inst"]) or 0)
            e = float(b.get("entry") or 0)
            margin = float(b.get("margin") or 0)
            if m > 0 and e > 0 and margin > 0:
                side = str(b.get("side") or "short")
                px_ret = (m / e - 1.0) if side == "long" else (e - m) / e
                b["mark_1h"] = b.get("mark")
                b["mark"] = m
                b["upl"] = round(margin * lever * px_ret, 4)
                b["mark_src"] = "live_mark"
        mm, nn, book_rows = _compare_books(
            live_pos,
            bt_book,
            live_cool=cool_map,
            independent=bool(independent),
        )
        mismatches.extend(mm)
        notes.extend(nn)
    elif live_pos and not bt_book.get("open"):
        # live has positions, BT empty — only flag if day_flow wants entries
        if expect_sides and action not in {"wait_freeze", "wait_refill", "wait_block_last"}:
            mismatches.append(
                "live open "
                + ",".join(x["inst"].split("-")[0] for x in live_pos)
                + " but independent BT book empty"
            )

    ok = len(mismatches) == 0
    out = {
        "ok": ok,
        "ts_bj": wall_now.strftime("%Y-%m-%d %H:%M:%S"),
        "asof_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
        "recon_lag_sec": lag_sec,
        "account": aid,
        "independent_bt": bool(independent),
        "latest_path": str(latest_p),
        "latest_age_sec": round(age_sec, 1),
        "live_action": action,
        "live_reason": live.get("reason"),
        "live_recommend": rec_path,
        "live_tp_pct": live.get("tp_pct"),
        "live_equity": live.get("equity"),
        "live_open_n": len(live_pos) if live_pos else len(legs),
        "live_sides": live_sides
        or sorted({str(x.get("side")) for x in live_pos}),
        "live_day_sl_count": live.get("day_sl_count", state.get("day_sl_count")),
        "seed": {
            "eq0": seed.get("eq0"),
            "eq_live": seed.get("eq_live"),
            "upl_live": seed.get("upl_live"),
            "open_n": len(seed.get("seed_open") or []),
            "open_insts": [x.get("inst") for x in (seed.get("seed_open") or [])],
            "open_sz": {
                str(x.get("inst") or "").split("-")[0]: x.get("sz")
                for x in (seed.get("seed_open") or [])
            },
            "trail_cool": list((seed.get("seed_trail_cool_until") or {}).keys()),
            "sl_cool": list((seed.get("seed_sl_cool_until") or {}).keys()),
            "seed_source": seed.get("seed_source"),
            "eq0_src": seed.get("eq0_src"),
            "day_start_eq": seed.get("day_start_eq"),
            "snap_path": seed.get("snap_path"),
        },
        "bt": {k: v for k, v in bt_side.items() if not str(k).startswith("_")},
        "book": {
            "live": live_pos,
            "bt": bt_book.get("open") or [],
            "bt_meta": {
                k: bt_book.get(k)
                for k in (
                    "mode",
                    "independent",
                    "sec",
                    "eq0",
                    "t0_ms",
                    "t1_ms",
                    "hour_ts",
                    "now_ms",
                    "n_hours",
                    "equity_end_mtm",
                    "equity_end_realized",
                    "n_enter",
                    "n_trail",
                    "n_sl",
                    "n_skip_trail_cool",
                    "n_open",
                    "seed_n",
                    "seed_trail_cool_n",
                    "seed_sl_cool_n",
                    "seed_equity",
                    "seed_open_n",
                    "seed_opens",
                    "seed_source",
                    "eq0_src",
                    "day_start_eq",
                    "cfg_tag",
                    "cfg_path",
                    "light_tip",
                    "use_1m_maps",
                    "full_ac_stack",
                    "parity_note",
                )
                if k in bt_book
            },
            "rows": book_rows,
        },
        "mismatches": mismatches,
        "notes": notes,
        "freeze_parity": freeze_parity,
    }
    out["book_id"] = TARGET_BOOK
    out["recommend"] = REC_NAME
    out_p = FLOW / f"live_bt_reconcile_{TARGET_BOOK or 'X'}_latest.json"
    out_p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    # also keep combined latest for chart/legacy readers
    (FLOW / "live_bt_reconcile_latest.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    hist = FLOW / "live_bt_reconcile_log.jsonl"
    with hist.open("a", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False) + "\n")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    # concise book table
    if book_rows:
        print("\nBOOK live vs BT:")
        print(
            f"{'sym':<10} {'L':>1} {'B':>1} {'side':<5} "
            f"{'live_sz':>8} {'bt_sz':>8} "
            f"{'live_upl':>9} {'bt_upl':>9} {'diff':>8} {'entryΔ%':>8}"
        )
        for r in book_rows:
            print(
                f"{r.get('sym',''):<10} "
                f"{'Y' if r.get('in_live') else '-':>1} "
                f"{'Y' if r.get('in_bt') else '-':>1} "
                f"{str(r.get('live_side') or r.get('bt_side') or ''):<5} "
                f"{float(r.get('live_sz') or 0):>8.0f} "
                f"{float(r.get('bt_sz') or 0):>8.0f} "
                f"{float(r.get('live_upl') or 0):>+9.2f} "
                f"{float(r.get('bt_upl') or 0):>+9.2f} "
                f"{float(r.get('upl_diff') or 0):>+8.2f} "
                f"{float(r.get('entry_diff_pct') or 0):>+8.3f}"
            )
    print(
        f"\nRECON_SUMMARY book={TARGET_BOOK} account={aid} "
        f"live_n={out.get('live_open_n')} bt_n={(bt_book or {}).get('n_open')} "
        f"live_eq={out.get('live_equity')} "
        f"bt_eq={(bt_book or {}).get('equity_end_mtm')} "
        f"ok={ok}",
        flush=True,
    )
    if mismatches:
        print("MISMATCHES:", flush=True)
        for m in mismatches:
            print(f"  ! {m}", flush=True)
    else:
        print("MISMATCHES: (none)", flush=True)
    return 0 if ok else 1


def main_loop(
    interval_sec: float = 300.0,
    *,
    books: list[str] | None = None,
    account: str = "",
    independent: bool = True,
) -> int:
    """Keep maps warm; each tick runs BT to asof (default now−5min), not wall now."""
    FLOW.mkdir(parents=True, exist_ok=True)
    maps: dict[str, Any] | None = None
    n = 0
    interval_sec = max(60.0, float(interval_sec))
    lag_sec = _recon_lag_sec()
    books = [b.strip().upper() for b in (books or ["A", "C"]) if b.strip()]
    if not books:
        books = ["A", "C"]
    mode = "independent_incremental" if independent else "synced_full_ac_to_asof"
    print(
        f"RECON_LOOP start books={','.join(books)} interval={interval_sec:.0f}s "
        f"lag={lag_sec:.0f}s mode={mode} stack=full_ac_recommend "
        f"account={account or '(auto)'} "
        f"(整点后等{lag_sec:.0f}s拉K算冻榜; asof=wall-lag; maps tip-merge"
        + ("; indep=ckpt续跑" if independent else "")
        + ")",
        flush=True,
    )
    while True:
        n += 1
        _sleep_past_live_hour_open(lag_sec)
        t0 = time.time()
        try:
            if maps is None:
                maps = _load_maps()
            asof = datetime.now(tz=BJ) - timedelta(seconds=lag_sec)
            maps = _ensure_maps_asof_hour(maps, asof)
            rcs: list[int] = []
            for b in books:
                rc = main(
                    maps=maps,
                    light_tip=False,
                    book=b,
                    account=account if _infer_book(account) == b else "",
                    independent=bool(independent),
                )
                rcs.append(int(rc))
            elapsed = time.time() - t0
            # Compact chat-facing summary (one line per book)
            lines: list[str] = []
            for b in books:
                p = FLOW / f"live_bt_reconcile_{b}_latest.json"
                try:
                    d = _load_json(p)
                    mm = d.get("mismatches") or []
                    fp = d.get("freeze_parity") if isinstance(d.get("freeze_parity"), dict) else {}
                    fz = ""
                    if fp:
                        fz = (
                            f" freeze={'OK' if fp.get('ok') else 'DRIFT'}"
                            f"(n={fp.get('live_n')}/{fp.get('bt_n')}"
                            f" j={fp.get('jaccard')})"
                        )
                    lines.append(
                        f"{b}:{'OK' if d.get('ok') else 'FAIL'} "
                        f"{d.get('ts_bj') or '?'} asof={d.get('asof_bj') or '?'} "
                        f"{d.get('account') or '?'} "
                        f"act={d.get('live_action')}/{d.get('live_reason')} "
                        f"open={d.get('live_open_n')} mm={len(mm)}"
                        + fz
                        + (f" [{'; '.join(str(x) for x in mm[:2])}]" if mm else "")
                    )
                except Exception as e:
                    lines.append(f"{b}:ERR {e!r}")
            summary = " | ".join(lines)
            print(
                f"RECON_TICK n={n} books={books} rcs={rcs} wall={elapsed:.1f}s "
                f"lag={lag_sec:.0f}s next_in={max(0.0, interval_sec - elapsed):.0f}s",
                flush=True,
            )
            print(f"RECON_CHAT {summary}", flush=True)
            # Cursor wake: agent should paste RECON_CHAT into this chat.
            print(
                "AGENT_LOOP_TICK_live_bt_recon "
                + json.dumps(
                    {
                        "prompt": (
                            "对账刚跑完一轮。用一两句话把 "
                            "runs/bt_flows/live_bt_reconcile_A_latest.json 与 "
                            "live_bt_reconcile_C_latest.json 的结果贴到本聊天："
                            "ok/ts/account/action/open/mismatches。不要改代码。"
                        ),
                        "n": n,
                        "summary": summary,
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        except Exception as e:
            elapsed = time.time() - t0
            print(f"RECON_TICK n={n} ERROR {e!r} wall={elapsed:.1f}s", flush=True)
            maps = None  # force reload next tick
        sleep_for = max(5.0, interval_sec - (time.time() - t0))
        time.sleep(sleep_for)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Live↔BT A/C (or flip05) reconcile")
    ap.add_argument(
        "--loop",
        action="store_true",
        help="daemon: warm panel + hourly tip-merge; reconcile every RECON_LOOP_SEC",
    )
    ap.add_argument(
        "--interval",
        type=float,
        default=float(os.getenv("RECON_LOOP_SEC") or 300),
        help="loop interval seconds",
    )
    ap.add_argument(
        "--book",
        default=os.getenv("RECON_BOOK") or "",
        help="single book A|C|FLIP05 (oneshot); loop uses --books",
    )
    ap.add_argument(
        "--books",
        default=os.getenv("RECON_BOOKS") or "A,C",
        help="comma books for --loop (default A,C)",
    )
    ap.add_argument(
        "--account",
        default=os.getenv("RECON_ACCOUNT") or "",
        help="force accounts/<id> state dir",
    )
    ap.add_argument(
        "--seed-live",
        action="store_true",
        default=None,
        help="synced mode: seed current live equity/opens/cool, from now (DEFAULT)",
    )
    ap.add_argument(
        "--independent",
        action="store_true",
        help="cold-start day→asof (no live seed_open); still full A/C stack",
    )
    ap.add_argument(
        "--lag-sec",
        type=float,
        default=None,
        help="BT asof lag seconds (default RECON_LAG_SEC or 300); 0 = wall now",
    )
    args = ap.parse_args()
    if args.lag_sec is not None:
        os.environ["RECON_LAG_SEC"] = str(max(0.0, float(args.lag_sec)))
    # Default = synced (seed live). --independent opts out.
    # D 打板基线对账：默认强制独立冷启动（完全对齐台账栈，不种实盘仓）。
    if args.independent or str(os.getenv("RECON_INDEPENDENT") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        independent = True
    elif str(args.book or os.getenv("RECON_BOOK") or "").strip().upper() == "D":
        independent = True
        print("RECON D → force independent (D baseline)", flush=True)
    else:
        # Default synced (seed live). RECON_SEED_LIVE=0 forces independent.
        env_seed = str(os.getenv("RECON_SEED_LIVE") or "1").strip().lower()
        independent = env_seed in {"0", "false", "no"}
    if args.loop or str(os.getenv("RECON_LOOP") or "").strip() in {"1", "true", "yes"}:
        books = [x.strip() for x in str(args.books).split(",") if x.strip()]
        if args.book:
            books = [args.book]
        # D-only loop: never mix A/C
        if any(b.upper() == "D" for b in books) and len(books) == 1:
            independent = True
        raise SystemExit(
            main_loop(
                args.interval,
                books=books,
                account=str(args.account or ""),
                independent=independent,
            )
        )
    raise SystemExit(
        main(
            book=str(args.book or "A"),
            account=str(args.account or ""),
            independent=independent,
        )
    )
