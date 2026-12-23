#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 one BJ-day BT: seed equity 1300, yesterday (or --day YYYY-MM-DD)."""
from __future__ import annotations

import gc
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 1300.0
MAX_SLOTS = 8
FLOW = ROOT / "runs" / "bt_flows"


def day_bounds(day: str, day_end: str | None = None) -> tuple[int, int]:
    d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    d1 = datetime.strptime(day_end or day, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(days=1)
    return int(d0.timestamp() * 1000), int(d1.timestamp() * 1000)


def main() -> int:
    now = datetime.now(BJ)
    day_raw = (sys.argv[1] if len(sys.argv) > 1 else (now - timedelta(days=1)).strftime("%Y-%m-%d"))
    eq0 = float(sys.argv[2]) if len(sys.argv) > 2 else EQ0
    # optional: first3m | 180 | entry_block_first_sec
    block_first = 0
    if len(sys.argv) > 3:
        raw = str(sys.argv[3]).strip().lower()
        if raw in {"first3m", "3m", "180"}:
            block_first = 180
        else:
            try:
                block_first = max(0, int(float(raw)))
            except Exception:
                block_first = 0
    # optional end day: argv[4] YYYY-MM-DD, or day_raw as start..end / start:end
    day_end: str | None = None
    if ".." in day_raw or ":" in day_raw:
        sep = ".." if ".." in day_raw else ":"
        day, day_end = day_raw.split(sep, 1)
        day, day_end = day.strip(), day_end.strip()
    else:
        day = day_raw
        if len(sys.argv) > 4 and re.match(r"^\d{4}-\d{2}-\d{2}$", str(sys.argv[4]).strip()):
            day_end = str(sys.argv[4]).strip()

    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30

    t_lo, t_hi = day_bounds(day, day_end)
    label = day if not day_end or day_end == day else f"{day}_{day_end}"
    tag = f"eq{int(eq0)}" + (f"_first{block_first // 60}m" if block_first > 0 else "")
    print(f"day={label} eq0={eq0} block_first={block_first}s load panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    # need prior day for open24 + displace
    maps = h18._trim(maps, t_lo - 2 * bt.DAY_MS, t_hi)
    stamps_all = ob._all_hour_stamps(maps)
    stamps = [t for t in stamps_all if t_lo <= t < t_hi]
    if len(stamps) < 1:
        print(f"no stamps for {label}", flush=True)
        return 2
    print(
        f"hours={len(stamps)} "
        f"{datetime.fromtimestamp(stamps[0]/1000,BJ):%Y-%m-%d %H:%M}"
        f"->{datetime.fromtimestamp(stamps[-1]/1000,BJ):%Y-%m-%d %H:%M}",
        flush=True,
    )

    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - bt.DAY_MS, http_workers=1)
    ib.drop_cache_daily = False
    file_tag = label.replace("-", "")
    daily = FLOW / f"F_sl10_{file_tag}_{tag}_daily.csv"
    FLOW.mkdir(parents=True, exist_ok=True)
    deny: set[str] = set()
    deny_path = ROOT / "runs" / "deny_useless_like.json"
    if deny_path.exists():
        try:
            raw = json.loads(deny_path.read_text(encoding="utf-8"))
            for x in raw.get("instruments") or []:
                s = str(x).strip()
                if s:
                    deny.add(s)
            for b in raw.get("bases") or []:
                b = str(b).strip().upper()
                if b and "-" not in b:
                    deny.add(f"{b}-USDT-SWAP")
        except Exception as e:
            print(f"deny load fail: {e}", flush=True)
    print(f"deny={len(deny)} intrabar=ON exit_slip=limit0 min_age=30d", flush=True)
    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_first_sec=int(block_first),
        entry_block_last_sec=480,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=eq0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        min_list_age_days=30.0,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
        eod_flat=False,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass

    trades = r.get("trades") or []
    by_inst: dict[str, float] = {}
    entries: list[dict] = []
    for t in trades:
        by_inst[t["inst"]] = by_inst.get(t["inst"], 0.0) + float(t.get("pnl") or 0)
        et = int(t.get("entry_ts") or 0)
        xt = int(t.get("exit_ts") or 0)
        entries.append(
            {
                "inst": t.get("inst"),
                "side": t.get("side"),
                "entry_bj": datetime.fromtimestamp(et / 1000, BJ).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                if et
                else "",
                "exit_bj": datetime.fromtimestamp(xt / 1000, BJ).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                if xt
                else "",
                "entry_px": t.get("entry_px"),
                "rank_ret": t.get("rank_ret"),
                "margin": t.get("margin"),
                "reason": t.get("reason"),
                "px_ret": t.get("px_ret"),
                "pnl": t.get("pnl"),
                "eq_after": t.get("eq_after"),
                "mtm_after": t.get("mtm_after"),
                "hold_h": t.get("hold_h"),
                "entry_ts": et,
                "exit_ts": xt,
            }
        )
    open_end = r.get("open_legs_end") or []
    for L in open_end:
        et = int(L.get("entry_ts") or 0)
        by_inst[L["inst"]] = by_inst.get(L["inst"], 0.0) + float(L.get("u_pnl") or 0)
        entries.append(
            {
                "inst": L.get("inst"),
                "side": L.get("side"),
                "entry_bj": datetime.fromtimestamp(et / 1000, BJ).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                if et
                else "",
                "exit_bj": f"{day_end or day} 24:00:00",
                "entry_px": L.get("entry_px"),
                "rank_ret": L.get("rank_ret"),
                "margin": L.get("margin"),
                "reason": "open_mtm",
                "px_ret": None,
                "pnl": L.get("u_pnl"),
                "eq_after": r.get("equity_end_realized"),
                "mtm_after": r.get("equity_end_mtm"),
                "hold_h": None,
                "entry_ts": et,
                "exit_ts": None,
                "last_px": L.get("last_px"),
            }
        )
    entries.sort(key=lambda x: int(x.get("entry_ts") or 0))

    path = FLOW / f"F_sl10_{file_tag}_{tag}.json"
    trades_path = FLOW / f"F_sl10_{file_tag}_{tag}_trades.json"
    trades_csv = FLOW / f"F_sl10_{file_tag}_{tag}_trades.csv"
    equity_csv = FLOW / f"F_sl10_{file_tag}_{tag}_equity.csv"

    out = {
        "day": day,
        "day_end": day_end or day,
        "eq0": eq0,
        "entry_block_first_sec": int(block_first),
        "parity": (
            "F_sl10 compound eq*0.95/8; open24 full univ; displace; last8m; hold18; intrabar"
            + (f"; first{block_first // 60}m stop" if block_first else "")
            + "; eod_flat=OFF (open MTM in equity)"
        ),
        "n_hours": len(stamps),
        "range": r.get("range"),
        "pnl": r.get("pnl"),
        "ret_pct": r.get("ret_pct"),
        "equity_end": r.get("equity_end"),
        "equity_end_realized": r.get("equity_end_realized"),
        "equity_end_mtm": r.get("equity_end_mtm"),
        "n_open_end": r.get("n_open_end"),
        "eod_flat": r.get("eod_flat"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_day_melt": r.get("n_day_melt"),
        "n_trades": len(trades),
        "open_legs_end": open_end,
        "top_inst": sorted(
            [{"inst": k, "pnl": round(v, 2)} for k, v in by_inst.items()],
            key=lambda x: -x["pnl"],
        )[:8],
        "worst_inst": sorted(
            [{"inst": k, "pnl": round(v, 2)} for k, v in by_inst.items()],
            key=lambda x: x["pnl"],
        )[:5],
        "daily_csv": str(daily),
        "equity_csv": str(equity_csv),
        "trades_csv": str(trades_csv),
        "entries": entries,
    }
    base_path = FLOW / f"F_sl10_{file_tag}_eq{int(eq0)}.json"
    if block_first > 0 and base_path.exists():
        try:
            base = json.loads(base_path.read_text(encoding="utf-8"))
            out["vs_noblock"] = {
                "dPnl": round(float(out["pnl"] or 0) - float(base.get("pnl") or 0), 2),
                "dRet_pp": round(
                    float(out["ret_pct"] or 0) - float(base.get("ret_pct") or 0), 2
                ),
                "base_pnl": base.get("pnl"),
                "base_ret": base.get("ret_pct"),
                "base_enter": base.get("n_enter"),
            }
        except Exception:
            pass
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    trades_path.write_text(
        json.dumps(
            {"n": len(entries), "entries": entries, "summary": path.name},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    import csv as _csv

    trade_cols = [
        "entry_bj",
        "exit_bj",
        "inst",
        "side",
        "entry_px",
        "last_px",
        "rank_ret",
        "margin",
        "reason",
        "px_ret",
        "pnl",
        "eq_after",
        "mtm_after",
        "hold_h",
        "entry_ts",
        "exit_ts",
    ]
    try:
        tf = trades_csv
        with tf.open("w", encoding="utf-8-sig", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=trade_cols, extrasaction="ignore")
            w.writeheader()
            for e in entries:
                w.writerow(e)
    except PermissionError:
        trades_csv = FLOW / f"F_sl10_{file_tag}_{tag}_trades_with_eq.csv"
        out["trades_csv"] = str(trades_csv)
        with trades_csv.open("w", encoding="utf-8-sig", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=trade_cols, extrasaction="ignore")
            w.writeheader()
            for e in entries:
                w.writerow(e)
    # Daily equity change (from simulator daily_log / daily csv)
    eq_cols = [
        "day",
        "eq",
        "mtm",
        "day_pnl",
        "day_ret_pct",
        "dd",
        "peak",
        "min_mtm",
        "n_enter",
        "n_tp",
        "n_sl",
        "n_maxhold",
        "n_open",
        "n_exit",
    ]
    with equity_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=eq_cols, extrasaction="ignore")
        w.writeheader()
        for row in r.get("daily") or []:
            w.writerow({k: row.get(k) for k in eq_cols})

    rule = (
        f"first{block_first // 60}m stop"
        if block_first > 0
        else "no first-block"
    )
    lines = [
        f"=== F_sl10 {label} seed={eq0:g}U {rule} eod_flat=OFF ===",
        f"hours={len(stamps)} sizing=COMPOUND eq*0.95/{MAX_SLOTS} block_first={block_first}s",
        f"pnl={out['pnl']} ret%={out['ret_pct']} "
        f"eq_end_mtm={out.get('equity_end_mtm')} eq_realized={out.get('equity_end_realized')} "
        f"open_end={out.get('n_open_end')} dd%={out['dd']}",
        f"enter={out['n_enter']} tp={out['n_tp']} sl={out['n_sl']} maxhold={out['n_maxhold']} "
        f"win%={out['win_exit_pct']} melt={out['n_day_melt']}",
        f"open_legs: {open_end}",
        f"top: {out['top_inst']}",
        f"worst: {out['worst_inst']}",
    ]
    if out.get("vs_noblock"):
        v = out["vs_noblock"]
        lines.append(
            f"vs no_block: dPnl={v['dPnl']:+}U dRet={v['dRet_pp']:+}pp "
            f"(base pnl={v['base_pnl']} enter={v['base_enter']})"
        )
    lines.append("--- entries (开单) ---")
    for e in entries:
        lines.append(
            f"{e['entry_bj']} {e['inst']} {e['side']} px={e['entry_px']} "
            f"rank={e['rank_ret']} m={e['margin']} → {e['reason']} "
                f"pnl={e['pnl']} eq={e.get('eq_after')} mtm={e.get('mtm_after')} "
                f"exit={e['exit_bj']} hold={e['hold_h']}h"
        )
    lines.append(f"trades_csv={trades_csv}")
    lines.append(f"equity_csv={equity_csv}")
    lines.append(f"trades_json={trades_path}")
    lines.append(f"json={path}")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
