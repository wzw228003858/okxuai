#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hourly live↔BT monitor for eq500 local session.

Goal: measure how close live (ticker hour-freeze) is to the *normal* BT path
(1H open24 board) — do NOT inject live freeze into BT to force a match.

Accuracy for the BT engine itself:
- Runs only after the BJ hour closes (prev hour)
- ensure_missing + tip-refresh full USDT-SWAP 1H before BT
- Intrabar TP/SL resolve on by default
- BT boards = board_open24 (same as historical / last1y BT)
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=False)
for p in sorted((ROOT / "accounts").glob("*.env")):
    if p.stem.startswith("_") or p.stem == "default":
        continue
    load_dotenv(p, override=True)
    break

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402
from okxuai.live_board_regime import raw_board_top_n  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
SESSION = ROOT / "runs" / "live_session_eq500.json"
OUT_DIR = ROOT / "runs" / "bt_flows" / "live_eq500_hourly"


def _sym(inst: str) -> str:
    return str(inst).split("-")[0]


def _hour_key_ts(hour_key: str) -> int:
    dt = datetime.strptime(hour_key, "%Y-%m-%dT%H").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def _prev_hour_key(now: datetime | None = None) -> str:
    now = now or datetime.now(BJ)
    prev = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    return prev.strftime("%Y-%m-%dT%H")


def _load_session() -> dict:
    if not SESSION.exists():
        raise SystemExit(f"missing session {SESSION}")
    return json.loads(SESSION.read_text(encoding="utf-8"))


def _load_recommend() -> dict:
    return json.loads((ROOT / "runs" / "recommend_F_sl10.json").read_text(encoding="utf-8"))


def _load_deny(rec: dict) -> set[str]:
    if not bool(rec.get("deny_skip_enabled", True)):
        return set()
    name = str(rec.get("deny_file") or "deny_useless_like.json")
    path = ROOT / "runs" / name
    if not path.exists():
        return set()
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    if isinstance(raw, list):
        for x in raw:
            s = str(x).strip()
            if not s:
                continue
            out.add(s if "-" in s else f"{s.upper()}-USDT-SWAP")
        return out
    for b in raw.get("bases") or raw.get("instruments") or []:
        s = str(b).strip()
        if not s:
            continue
        out.add(s if "-" in s else f"{s.upper()}-USDT-SWAP")
    return out


def _tip_1h(*, tip_limit: int = 36, workers: int = 12) -> int:
    # Always align universe first (new listings / missing 1H files).
    try:
        from okxuai.history import ensure_missing_usdt_swap_1h

        sync = ensure_missing_usdt_swap_1h(min_bars=1, once_per_process=False)
        print(f"universe sync: {sync}", flush=True)
    except Exception as e:
        print(f"universe sync skip: {e}", flush=True)

    cdir = ROOT / "data" / "candles"
    insts: list[str] = []
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        insts.append(f"{'_'.join(parts[:-2])}-USDT-SWAP")
    if str(os.environ.get("BT_SKIP_TIP") or "").lower() in {"1", "true", "yes", "on"}:
        return len(insts)
    t0 = time.time()

    def _one(inst: str) -> None:
        try:
            ensure_candles(
                inst, "1H", limit=tip_limit + 5, tip_limit=tip_limit, refresh_tip=True
            )
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(_one, i) for i in insts]
        for f in as_completed(futs):
            f.result()
    print(f"tip 1H n={len(insts)} sec={time.time()-t0:.1f}", flush=True)
    return len(insts)


def _load_panel() -> dict[str, list[list[str]]]:
    panel: dict[str, list[list[str]]] = {}
    cdir = ROOT / "data" / "candles"
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        inst = f"{'_'.join(parts[:-2])}-USDT-SWAP"
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= 30:
            panel[inst] = rows
    return panel


def _live_snap(account: str, hour_key: str) -> dict | None:
    safe = hour_key.replace(":", "").replace("/", "-")
    p = ROOT / "runs" / "accounts" / account / "hour_snaps" / f"{safe}.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    latest = ROOT / "runs" / "accounts" / account / "live_board_crush_latest.json"
    if latest.exists():
        raw = json.loads(latest.read_text(encoding="utf-8"))
        bf = raw.get("board_freeze") or {}
        if str(bf.get("hour_key") or "") == hour_key:
            return {
                "hour_key": hour_key,
                "board_freeze": bf,
                "equity": raw.get("equity"),
                "action": raw.get("action"),
                "session": raw.get("session"),
            }
    return None


def _live_entries(account: str, hour_key: str) -> list[dict]:
    """Entries opened in this BJ hour from state (+ snap)."""
    sess = f"{hour_key[:10]}_h{hour_key[-2:]}"
    out: list[dict] = []
    st = ROOT / "runs" / "accounts" / account / "live_board_crush_state.json"
    if st.exists():
        raw = json.loads(st.read_text(encoding="utf-8"))
        for leg in raw.get("open_legs") or []:
            if str(leg.get("session_key") or "") == sess:
                out.append(
                    {
                        "inst": str(leg.get("inst_id")),
                        "entry": leg.get("entry"),
                        "sz": leg.get("sz"),
                        "opened_ts": leg.get("opened_ts"),
                        "side": leg.get("side") or "short",
                        "source": "open_legs",
                    }
                )
        # also closed legs tracked in session_track if present
        track = (raw.get("session_track") or {}).get(sess) or {}
        for leg in track.get("legs") or track.get("entries") or []:
            if isinstance(leg, dict) and leg.get("inst_id"):
                inst = str(leg["inst_id"])
                if not any(x["inst"] == inst for x in out):
                    out.append(
                        {
                            "inst": inst,
                            "entry": leg.get("entry"),
                            "sz": leg.get("sz"),
                            "opened_ts": leg.get("opened_ts"),
                            "side": leg.get("side") or "short",
                            "source": "session_track",
                        }
                    )
    return out


def _bt_params(rec: dict) -> dict:
    lc = dict(rec.get("live_cfg") or {})
    g = dict(rec.get("gates") or {})
    return {
        "eq0": 500.0,
        "lever": float(lc.get("lever") or rec.get("lever") or 5),
        "max_slots": int(lc.get("max_slots") or rec.get("max_slots") or 8),
        "tp": float(lc.get("tp") or rec.get("tp") or 0.03),
        "sl": float(lc.get("sl") or rec.get("sl") or 0.1),
        "max_hold_h": float(lc.get("max_hold_h") or rec.get("max_hold_h") or 18),
        "top_n": int(lc.get("top_n") or rec.get("top_n") or 5),
        "cool": bool(lc.get("cool_enabled", rec.get("cool_enabled", False))),
        "deny_skip": bool(rec.get("deny_skip_enabled", True)),
        "sl_inst_cool_h": float(lc.get("sl_inst_cool_sec") or rec.get("sl_inst_cool_sec") or 3600)
        / 3600.0
        if bool(lc.get("sl_inst_cool_enabled", rec.get("sl_inst_cool_enabled", True)))
        else 0.0,
        "consec_sl_cap": int(lc.get("consec_sl_cap") or rec.get("consec_sl_cap") or 3)
        if bool(lc.get("consec_sl_enabled", rec.get("consec_sl_enabled", True)))
        else 0,
        "consec_sl_cool_h": float(lc.get("consec_sl_cool_h") or rec.get("consec_sl_cool_h") or 12),
        "consec_sl_flat": bool(lc.get("consec_sl_flat", rec.get("consec_sl_flat", True))),
        "daily_loss_frac": float(lc.get("daily_loss_frac") or rec.get("daily_loss_frac") or 0.17)
        if bool(lc.get("daily_loss_enabled", rec.get("daily_loss_enabled", True)))
        else 0.0,
        "daily_loss_cross_day": bool(
            lc.get("daily_loss_cross_day", rec.get("daily_loss_cross_day", False))
        ),
        "board_displace_filter": bool(g.get("board_displace_filter", True)),
        "min_list_age_days": float(rec.get("min_list_age_days") or 30),
        "min_abs_ret": float(g.get("min_abs_ret") or 0.05),
        "max_abs_ret": float(g.get("max_abs_ret") or 0.3),
        "min_disp": float(g.get("min_disp") or 0.08),
        "min_vol": float(g.get("min_vol") or 20e6),
        "entry_block_last_sec": int(rec.get("entry_block_last_sec") or 480),
        # Hard last-8m block (no soft live-Top5 reopen; keeps BT↔live uncoupled).
        "entry_block_last_require_live": bool(
            rec.get("entry_block_last_require_live", False)
        ),
        "entry_window_sec": 0,  # no_window anytime
    }


def main() -> int:
    sess = _load_session()
    rec = _load_recommend()
    account = str(sess.get("account") or "wzwzh")
    eq0 = float(sess.get("eq0") or 500)
    live_start_ms = int(sess.get("live_start_ms") or 0)
    live_start_bj = str(sess.get("live_start_bj") or "")

    hour_key = (os.environ.get("BT_HOUR") or "").strip() or _prev_hour_key()
    hour_ts = _hour_key_ts(hour_key)
    hour_end = hour_ts + HOUR_MS - 1

    skip_hours = {
        str(x).strip()
        for x in (sess.get("skip_compare_hours") or [])
        if str(x).strip()
    }
    if hour_key in skip_hours:
        print(f"SKIP hour={hour_key} listed in session.skip_compare_hours", flush=True)
        return 0

    # If compare hour ends before live started, skip
    if hour_end < live_start_ms:
        print(
            f"SKIP hour={hour_key} ends before live_start={live_start_bj}",
            flush=True,
        )
        return 0

    params = _bt_params(rec)
    params["eq0"] = eq0
    deny = _load_deny(rec) if params["deny_skip"] else set()
    seed_open = list(sess.get("seed_legs") or [])
    if not seed_open and sess.get("positions_at_start"):
        for p in sess.get("positions_at_start") or []:
            if not isinstance(p, dict):
                continue
            seed_open.append(
                {
                    "inst": p.get("inst") or p.get("inst_id"),
                    "side": p.get("side") or "short",
                    "entry": p.get("entry"),
                    "entry_ts": p.get("entry_ts")
                    or int(float(p.get("opened_ts") or 0) * 1000),
                    "margin": p.get("margin") or p.get("imr"),
                    "rank_ret": p.get("rank_ret") or 0.0,
                }
            )

    print(
        f"MONITOR hour={hour_key} live_start={live_start_bj} eq0={eq0} "
        f"deny={len(deny)} slots={params['max_slots']} seed_legs={len(seed_open)}",
        flush=True,
    )

    _tip_1h(
        tip_limit=int(os.environ.get("BT_TIP_LIMIT") or 48),
        workers=int(os.environ.get("BT_TIP_WORKERS") or 8),
    )
    panel = _load_panel()
    maps = bt._maps(panel)
    # stamps: hour opens from live_start hour through compare hour
    start_hour = (live_start_ms // HOUR_MS) * HOUR_MS
    stamps = list(range(start_hour, hour_ts + 1, HOUR_MS))
    print(f"panel={len(panel)} stamps={len(stamps)} {stamps[0]}→{stamps[-1]}", flush=True)

    # Normal BT board (1H open24) — do NOT inject live ticker freeze.
    vol_idx = bt.build_vol_prefix(maps)
    board = bt.board_open24(
        maps, hour_ts, vol_idx=vol_idx, min_board_vol=params["min_vol"]
    )
    rets = dict(board.get("rets") or {})
    bt_raw_top = raw_board_top_n(rets, top_n=params["top_n"], long_board=False)
    bt_board_src = "1h_open24"

    # Accuracy for exits: intrabar ON unless BT_INTRA=0
    use_intra = str(os.environ.get("BT_INTRA") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    t_bt0 = time.time()
    ib = None
    if use_intra:
        # Full 30m→1m refine (do not stamp early TPs at coarse bar open / :30).
        os.environ.setdefault("BT_INTRA_CASCADE", "1m")
        ib = IntraBarResolver(
            offline=False,
            keep_from_ms=int(start_hour) - bt.DAY_MS,
            http_workers=int(os.environ.get("BT_WORKERS") or 6),
        )
        print(
            "BT intrabar=ON cascade→1m (exit t_hit); board=1H open24 (normal BT)",
            flush=True,
        )
    else:
        os.environ.setdefault("BT_INTRA_CASCADE", "off")
        print("BT intrabar=OFF; board=1H open24 (normal BT)", flush=True)

    bt.TOP_N = int(params["top_n"])
    bt.GATES = dict(bt.GATES)
    bt.GATES["min_abs_ret"] = float(params["min_abs_ret"])
    bt.GATES["max_abs_ret"] = float(params["max_abs_ret"])
    bt.GATES["min_disp"] = float(params["min_disp"])
    bt.GATES["min_vol"] = float(params["min_vol"])

    res = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        eq0=eq0,
        lever=params["lever"],
        cool=params["cool"],
        t0=start_hour,
        t1=hour_end + 1,
        max_slots=params["max_slots"],
        tp=params["tp"],
        sl=params["sl"],
        max_hold_h=int(params["max_hold_h"]),
        sl_cool_h=params["sl_inst_cool_h"],
        entry_window_sec=0,
        entry_block_last_sec=params["entry_block_last_sec"],
        entry_block_last_require_live=bool(
            params.get("entry_block_last_require_live", False)
        ),
        keep_trades=True,
        seed_open=seed_open or None,
        consec_sl_cap=params["consec_sl_cap"],
        consec_sl_cool_h=params["consec_sl_cool_h"],
        consec_sl_flat=params["consec_sl_flat"],
        daily_loss_frac=params["daily_loss_frac"],
        daily_loss_cross_day=params["daily_loss_cross_day"],
        board_displace_filter=params["board_displace_filter"],
        min_list_age_days=params["min_list_age_days"],
        board_override=None,
        intrabar=ib,
        eod_flat=False,
    )
    print(
        f"BT done sec={time.time()-t_bt0:.1f} "
        f"eq_mtm={res.get('equity_end_mtm')} "
        f"eq_mtm_clamped={res.get('equity_end_mtm_clamped')} "
        f"eq_real={res.get('equity_end_realized')} "
        f"mark={res.get('mtm_mark')} open_end={res.get('n_open_end')} "
        f"enter={res.get('n_enter')} board_src={bt_board_src}",
        flush=True,
    )

    trades = list(res.get("trades") or [])
    bt_hour_entries = []
    seen_entry: set[str] = set()
    for tr in trades:
        ets = int(tr.get("entry_ts") or tr.get("ts") or 0)
        if hour_ts <= ets < hour_ts + HOUR_MS:
            bt_hour_entries.append(tr)
            inst = str(tr.get("inst") or tr.get("inst_id") or "")
            if inst:
                seen_entry.add(inst)
    # Still-open legs opened this hour are not in closed trades — count them too.
    for leg in res.get("open_legs_end") or []:
        ets = int(leg.get("entry_ts") or 0)
        inst = str(leg.get("inst") or "")
        if not inst or inst in seen_entry:
            continue
        if hour_ts <= ets < hour_ts + HOUR_MS:
            bt_hour_entries.append(leg)
            seen_entry.add(inst)

    # Exit timeline for this hour (parity debug)
    bt_hour_exits = []
    for tr in trades:
        xts = int(tr.get("exit_ts") or 0)
        if hour_ts <= xts < hour_ts + HOUR_MS:
            bt_hour_exits.append(
                {
                    "inst": tr.get("inst"),
                    "exit_ts": xts,
                    "reason": tr.get("reason"),
                    "entry_ts": tr.get("entry_ts"),
                }
            )
    bt_hour_exits.sort(key=lambda x: int(x.get("exit_ts") or 0))

    live = _live_snap(account, hour_key)
    live_rets = dict(((live or {}).get("board_freeze") or {}).get("rets") or {})
    live_kind = str(((live or {}).get("board_freeze") or {}).get("kind") or "")
    live_top = (
        raw_board_top_n(live_rets, top_n=params["top_n"], long_board=False)
        if live_rets
        else []
    )
    live_entries = _live_entries(account, hour_key)
    live_insts = {e["inst"] for e in live_entries}
    bt_insts = {
        str(t.get("inst") or t.get("inst_id") or "")
        for t in bt_hour_entries
        if t.get("inst") or t.get("inst_id")
    }

    # Live book snapshot (state / latest) for open-set compare
    live_open_now: list[str] = []
    live_eq_now = None
    st_path = ROOT / "runs" / "accounts" / account / "live_board_crush_state.json"
    if st_path.exists():
        try:
            st_raw = json.loads(st_path.read_text(encoding="utf-8"))
            live_open_now = [
                _sym(str(x.get("inst_id")))
                for x in (st_raw.get("open_legs") or [])
                if x.get("inst_id")
            ]
        except Exception:
            pass
    latest_path = ROOT / "runs" / "accounts" / account / "live_board_crush_latest.json"
    if latest_path.exists():
        try:
            lr = json.loads(latest_path.read_text(encoding="utf-8"))
            live_eq_now = lr.get("equity")
            if not live_open_now:
                live_open_now = [
                    _sym(str(x.get("inst_id")))
                    for x in (lr.get("legs") or [])
                    if x.get("inst_id")
                ]
        except Exception:
            pass
    bt_open_end = [
        _sym(str(x.get("inst")))
        for x in (res.get("open_legs_end") or [])
        if x.get("inst")
    ]

    diffs: list[dict] = []
    if set(live_open_now) != set(bt_open_end):
        diffs.append(
            {
                "sev": "warn",
                "code": "open_book_mismatch",
                "msg": "对照时刻持仓集合不一致（live state vs BT open_end）",
                "live_only": sorted(set(live_open_now) - set(bt_open_end)),
                "bt_only": sorted(set(bt_open_end) - set(live_open_now)),
                "live": live_open_now,
                "bt": bt_open_end,
            }
        )
    if not live:
        diffs.append(
            {
                "sev": "info",
                "code": "no_live_snap",
                "msg": f"无 live hour_snap for {hour_key}（该小时未跑实盘或未落盘）",
            }
        )
    else:
        # Expected gap to report: live ticker freeze vs BT 1H open24.
        if live_kind and live_kind != "1h":
            diffs.append(
                {
                    "sev": "info",
                    "code": "rank_source",
                    "msg": (
                        f"榜单源: live={live_kind} vs BT=1h_open24 "
                        f"（故意不迎合；用来看一致可能性）"
                    ),
                    "live_top": [_sym(x) for x in live_top],
                    "bt_top": [_sym(x) for x in bt_raw_top],
                }
            )
        only_l = [x for x in live_top if x not in bt_raw_top]
        only_b = [x for x in bt_raw_top if x not in live_top]
        if only_l or only_b:
            diffs.append(
                {
                    "sev": "warn",
                    "code": "raw_top_mismatch",
                    "msg": "冻榜 TopN 不一致（live ticker vs BT 1H）",
                    "live_only": [_sym(x) for x in only_l],
                    "bt_only": [_sym(x) for x in only_b],
                }
            )

    if live_insts or bt_insts:
        if live_insts - bt_insts or bt_insts - live_insts:
            diffs.append(
                {
                    "sev": "error",
                    "code": "entry_mismatch",
                    "msg": "该小时开仓币种不一致",
                    "live_only": [_sym(x) for x in live_insts - bt_insts],
                    "bt_only": [_sym(x) for x in bt_insts - live_insts],
                    "live": [_sym(x) for x in live_insts],
                    "bt": [_sym(x) for x in bt_insts],
                }
            )

    report = {
        "ts_bj": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "session": sess,
        "hour_key": hour_key,
        "parity": {
            "aligned": [
                "eq0 from session (realized book = totalEq−upl when seeded)",
                "BT window from live_start + seed_open legs (no flatten adopt)",
                "deny/min_list_age/displace/melt/consec_sl from recommend",
                "prev-hour compare only",
                "BT board = normal 1H open24 (same as historical BT)",
                f"intrabar={'ON' if use_intra else 'OFF'} for BT exits",
                "hour-end MTM = 1H close unclamped (live totalEq comparable)",
                "compare-only: last-8m soft gate vs ticker-like TopN (require_live)",
            ],
            "gaps": [
                "live entry freeze = ticker last/open24h; BT = 1H open/open24",
                "live entry px = ticker last; BT entry ≈ 1H open",
                "fill timing within hour may differ (30s poll vs BT path)",
                "soft TopN in compare BT is last/open24 proxy (not archived ticker tape)",
                "BT hour-end equity = 1H close MTM unclamped (≈ live totalEq); residual = fee/funding/ctVal",
            ],
            "intent": (
                "Do not force BT freeze to copy live; measure consistency. "
                "Only last-8m soft Top5 is compare-aligned."
            ),
        },
        "live": {
            "kind": live_kind,
            "equity": (live or {}).get("equity"),
            "equity_now": live_eq_now,
            "raw_top": [_sym(x) for x in live_top],
            "entries": [_sym(e["inst"]) for e in live_entries],
            "entries_detail": live_entries,
            "open_now": live_open_now,
        },
        "bt": {
            "equity_end": res.get("equity_end") or res.get("equity"),
            "equity_end_mtm": res.get("equity_end_mtm"),
            "equity_end_mtm_clamped": res.get("equity_end_mtm_clamped"),
            "mtm_mark": res.get("mtm_mark"),
            "pnl": res.get("pnl"),
            "n_trades": res.get("n_trades") or res.get("n_enter"),
            "n_open_end": res.get("n_open_end"),
            "raw_top": [_sym(x) for x in bt_raw_top],
            "hour_entries": [_sym(x) for x in bt_insts],
            "hour_trades_n": len(bt_hour_entries),
            "hour_exits": [
                {
                    "inst": _sym(str(x.get("inst") or "")),
                    "exit_bj": datetime.fromtimestamp(
                        int(x["exit_ts"]) / 1000, BJ
                    ).strftime("%H:%M:%S"),
                    "reason": x.get("reason"),
                }
                for x in bt_hour_exits
            ],
            "dd": res.get("dd") or res.get("max_dd"),
            "seed_n": len(seed_open),
            "open_end": bt_open_end,
        },
        "diffs": diffs,
        "bt_intra": "on" if use_intra else "off",
        "bt_board_src": bt_board_src,
    }

    # Equity parity: live hour-snap totalEq vs BT 1H-close unclamped MTM
    live_eq = (live or {}).get("equity")
    bt_eq = res.get("equity_end_mtm")
    try:
        live_eq_f = float(live_eq) if live_eq is not None else None
        bt_eq_f = float(bt_eq) if bt_eq is not None else None
    except Exception:
        live_eq_f = bt_eq_f = None
    if live_eq_f is not None and bt_eq_f is not None and live_eq_f > 0:
        gap = bt_eq_f - live_eq_f
        gap_pct = gap / live_eq_f * 100.0
        report["equity_gap"] = {
            "live": round(live_eq_f, 2),
            "bt_mtm_1h_close": round(bt_eq_f, 2),
            "gap": round(gap, 2),
            "gap_pct": round(gap_pct, 2),
        }
        if abs(gap) >= 15.0 or abs(gap_pct) >= 2.0:
            diffs.append(
                {
                    "sev": "warn",
                    "code": "equity_gap",
                    "msg": (
                        f"小时末权益差 live={live_eq_f:.1f} vs BT(1H close)={bt_eq_f:.1f} "
                        f"gap={gap:+.1f} ({gap_pct:+.2f}%)"
                    ),
                    "live": round(live_eq_f, 2),
                    "bt": round(bt_eq_f, 2),
                    "gap": round(gap, 2),
                }
            )
            report["diffs"] = diffs

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{hour_key.replace(':', '')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    latest = OUT_DIR / "latest.json"
    latest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("--- LIVE ---", flush=True)
    print(
        f"  kind={live_kind or '-'} top={report['live']['raw_top']} "
        f"entries={report['live']['entries']} eq={report['live']['equity']}",
        flush=True,
    )
    print("--- BT ---", flush=True)
    print(
        f"  top={report['bt']['raw_top']} hour_entries={report['bt']['hour_entries']} "
        f"exits={report['bt'].get('hour_exits')} "
        f"eq_mtm={report['bt']['equity_end_mtm']} "
        f"mark={report['bt'].get('mtm_mark')} pnl={report['bt']['pnl']}",
        flush=True,
    )
    if report.get("equity_gap"):
        g = report["equity_gap"]
        print(
            f"--- EQUITY --- live={g['live']} bt_1h_close={g['bt_mtm_1h_close']} "
            f"gap={g['gap']:+.2f} ({g['gap_pct']:+.2f}%)",
            flush=True,
        )
    print("--- DIFFS ---", flush=True)
    if not diffs:
        print("  OK none", flush=True)
    for d in diffs:
        print(f"  [{d.get('sev')}] {d.get('code')}: {d.get('msg')}", flush=True)
        for k in ("live_only", "bt_only", "live", "bt", "live_top", "bt_top"):
            if k in d:
                print(f"    {k}={d[k]}", flush=True)
    print(f"wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
