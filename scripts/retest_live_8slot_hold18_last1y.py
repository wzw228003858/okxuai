#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y live-aligned compound BT + loss-day vs BTC/ETH up attribution.

Live pack: anytime 8-slot, no window, TP3/SL10, SL cool 1h, max-hold 18h,
deny OFF, past5 cool OFF, compound eq*0.95/8. No day-end topup.
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y.json"
TXT = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y.txt"
DAILY = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_daily.csv"
LOSS = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_loss_days.json"
OUT_TOP = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500.json"
TXT_TOP = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500.txt"
DAILY_TOP = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500_daily.csv"

BJ = timezone(timedelta(hours=8))
MAJORS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")


def _paths_for_eq0(eq0: float) -> tuple[Path, Path, Path, Path]:
    """Separate artifacts when seed ≠ 500 so runs don't overwrite."""
    if abs(float(eq0) - 500.0) < 1e-9:
        return OUT, TXT, DAILY, LOSS
    tag = f"eq{int(round(float(eq0)))}"
    base = ROOT / "runs" / "bt_flows" / f"live_8slot_hold18_last1y_{tag}"
    return (
        Path(str(base) + ".json"),
        Path(str(base) + ".txt"),
        Path(str(base) + "_daily.csv"),
        Path(str(base) + "_loss_days.json"),
    )


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _ohlc(r) -> tuple[float, float]:
    if isinstance(r, dict):
        return float(r.get("o") or 0), float(r.get("c") or 0)
    return float(r[1]), float(r[4])


def _day_ret(maps: dict, inst: str, day: str) -> float | None:
    m = maps.get(inst) or {}
    if not m:
        return None
    rows = []
    for ts, r in m.items():
        dt = datetime.fromtimestamp(int(ts) / 1000.0, BJ)
        if dt.strftime("%Y-%m-%d") != day:
            continue
        try:
            o, c = _ohlc(r)
        except Exception:
            continue
        if o > 0 and c > 0:
            rows.append((int(ts), o, c))
    if not rows:
        return None
    rows.sort()
    return rows[-1][2] / rows[0][1] - 1.0


def _load_daily_csv(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        r = csv.reader(f)
        next(r, None)
        keys = [k for k, _zh in a6.DAILY_CSV_COLS]
        for parts in r:
            if not parts:
                continue
            rec: dict = {}
            for i, k in enumerate(keys):
                if i >= len(parts):
                    break
                v = parts[i]
                if k == "day":
                    rec[k] = v
                else:
                    try:
                        rec[k] = float(v)
                    except Exception:
                        rec[k] = v
            rows.append(rec)
    return rows


def _analyze_loss_days(daily: list[dict], maps: dict) -> dict:
    loss = [d for d in daily if float(d.get("day_pnl") or 0) < -1e-9]
    win = [d for d in daily if float(d.get("day_pnl") or 0) > 1e-9]
    flat = [d for d in daily if abs(float(d.get("day_pnl") or 0)) <= 1e-9]

    def tag(day: str) -> dict:
        rets = {k.split("-")[0]: _day_ret(maps, k, day) for k in MAJORS}
        btc, eth, sol = rets.get("BTC"), rets.get("ETH"), rets.get("SOL")
        up, dn = [], []
        for name, rr in (("BTC", btc), ("ETH", eth), ("SOL", sol)):
            if rr is None:
                continue
            (up if rr > 0 else dn).append(name)
        both_up = btc is not None and eth is not None and btc > 0 and eth > 0
        both_dn = btc is not None and eth is not None and btc < 0 and eth < 0
        return {
            "day": day,
            "btc": btc,
            "eth": eth,
            "sol": sol,
            "btc_eth_both_up": both_up,
            "btc_eth_both_dn": both_dn,
            "majors_up": up,
            "majors_dn": dn,
        }

    loss_tags = []
    for d in loss:
        t = tag(str(d["day"]))
        t.update(
            {
                "day_pnl": float(d.get("day_pnl") or 0),
                "day_ret_pct": float(d.get("day_ret_pct") or 0),
                "n_sl": int(d.get("n_sl") or 0),
                "n_tp": int(d.get("n_tp") or 0),
                "n_enter": int(d.get("n_enter") or 0),
                "n_maxhold": int(d.get("n_maxhold") or 0),
                "mtm": float(d.get("mtm") or 0),
            }
        )
        loss_tags.append(t)

    n = max(1, len(loss_tags))
    both_up_n = sum(1 for x in loss_tags if x["btc_eth_both_up"])
    both_dn_n = sum(1 for x in loss_tags if x["btc_eth_both_dn"])
    pnl_both_up = sum(x["day_pnl"] for x in loss_tags if x["btc_eth_both_up"])
    pnl_not = sum(x["day_pnl"] for x in loss_tags if not x["btc_eth_both_up"])

    all_tagged = []
    for d in daily:
        t = tag(str(d["day"]))
        t["day_pnl"] = float(d.get("day_pnl") or 0)
        all_tagged.append(t)
    both_up_days = [x for x in all_tagged if x["btc_eth_both_up"]]
    both_up_loss = [x for x in both_up_days if x["day_pnl"] < 0]
    both_up_win = [x for x in both_up_days if x["day_pnl"] > 0]

    return {
        "n_days": len(daily),
        "n_loss": len(loss),
        "n_win": len(win),
        "n_flat": len(flat),
        "loss_btc_eth_both_up": both_up_n,
        "loss_btc_eth_both_up_pct": round(100.0 * both_up_n / n, 1),
        "loss_btc_eth_both_dn": both_dn_n,
        "loss_btc_up": sum(1 for x in loss_tags if (x["btc"] or 0) > 0),
        "loss_eth_up": sum(1 for x in loss_tags if (x["eth"] or 0) > 0),
        "loss_pnl_when_btc_eth_up": round(pnl_both_up, 2),
        "loss_pnl_when_not": round(pnl_not, 2),
        "all_btc_eth_both_up_days": len(both_up_days),
        "both_up_days_strategy_loss": len(both_up_loss),
        "both_up_days_strategy_win": len(both_up_win),
        "both_up_days_loss_pct": round(
            100.0 * len(both_up_loss) / max(1, len(both_up_days)), 1
        ),
        "worst15": sorted(loss_tags, key=lambda x: x["day_pnl"])[:15],
        "loss_days": loss_tags,
    }


def _active_daily(daily: list[dict]) -> list[dict]:
    """Drop post-MIN_EQ frozen tail (mtm<50 and no trades)."""
    out = []
    for d in daily:
        mtm = float(d.get("mtm") or 0)
        traded = int(d.get("n_enter") or 0) + int(d.get("n_exit") or 0)
        if mtm < 50 and traded == 0 and out:
            # freeze started
            break
        out.append(d)
    return out


def _write_report(
    *,
    slim: dict,
    loss_rep: dict,
    out: Path,
    txt: Path,
    daily_path: Path,
    title: str,
) -> None:
    report = {
        "name": title,
        "sizing": slim.get("sizing", "COMPOUND"),
        "parity": {
            "universe": "full USDT-SWAP 1H",
            "slots": 8,
            "hold_h": 18,
            "sl_cool_h": 1,
            "deny": False,
            "past5_cool": False,
            "tp": 0.03,
            "sl": 0.10,
            "window": "none",
            "note": "last1y only (user asked); not random12",
        },
        "result": slim,
        "loss_vs_majors": {
            k: loss_rep[k] for k in loss_rep if k not in ("loss_days", "worst15")
        },
        "worst15_loss_days": loss_rep["worst15"],
    }
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {title} ===",
        f"range={slim.get('range')}",
        f"end={slim.get('equity_end')} pnl={slim.get('pnl'):+.1f} "
        f"dd={slim.get('dd')}% min={slim.get('min_eq')} peak={slim.get('peak')}",
        f"enter={slim.get('n_enter')} tp={slim.get('n_tp')} sl={slim.get('n_sl')} "
        f"maxhold={slim.get('n_maxhold')} win_exit%={slim.get('win_exit_pct')}",
        f"blew={slim.get('blew')} last_active={slim.get('last_active_day')} "
        f"topup_sum={slim.get('topup_sum')}",
        "",
        "=== loss days vs majors (active period only) ===",
        f"days win/loss/flat = {loss_rep['n_win']}/{loss_rep['n_loss']}/{loss_rep['n_flat']}",
        f"loss days BTC+ETH both UP: {loss_rep['loss_btc_eth_both_up']}/"
        f"{loss_rep['n_loss']} ({loss_rep['loss_btc_eth_both_up_pct']}%)",
        f"loss days BTC+ETH both DN: {loss_rep['loss_btc_eth_both_dn']}",
        f"loss pnl sum | BTC+ETH up: {loss_rep['loss_pnl_when_btc_eth_up']:+.1f} | "
        f"else: {loss_rep['loss_pnl_when_not']:+.1f}",
        f"ALL BTC+ETH-up days: {loss_rep['all_btc_eth_both_up_days']} → "
        f"strategy loss {loss_rep['both_up_days_strategy_loss']} "
        f"({loss_rep['both_up_days_loss_pct']}%), "
        f"win {loss_rep['both_up_days_strategy_win']}",
        "",
        "worst 15 loss days:",
        f"{'day':12} {'pnl':>10} {'btc%':>8} {'eth%':>8} {'sol%':>8} "
        f"{'both_up':>8} {'sl':>4} {'tp':>4}",
    ]
    for x in loss_rep["worst15"]:
        lines.append(
            f"{x['day']:12} {x['day_pnl']:+10.1f} "
            f"{(x['btc'] or 0)*100:+8.2f} {(x['eth'] or 0)*100:+8.2f} "
            f"{(x['sol'] or 0)*100:+8.2f} "
            f"{'Y' if x['btc_eth_both_up'] else 'N':>8} "
            f"{x['n_sl']:4d} {x['n_tp']:4d}"
        )
    lines += ["", f"wrote {out}", f"daily {daily_path}"]
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)


def _run_one(
    maps,
    stamps,
    *,
    topup: float,
    daily_path: Path,
    intrabar,
    eq0: float = 500.0,
) -> dict:
    return a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily_path,
        intrabar=intrabar,
        topup_floor=float(topup),
        keep_trades=False,
        eq0=float(eq0),
    )


def _parse_eq0(argv: list[str]) -> float:
    for i, a in enumerate(argv):
        if a == "--eq0" and i + 1 < len(argv):
            return float(argv[i + 1])
        if a.startswith("--eq0="):
            return float(a.split("=", 1)[1])
    return 500.0


def main() -> int:
    do_topup = "--topup" in sys.argv or "--both" in sys.argv
    analyze_only = "--analyze-only" in sys.argv
    # --topup alone skips compound recompute (use cached daily / prior run)
    run_compound = (not analyze_only) and (not do_topup or "--both" in sys.argv)
    eq0 = _parse_eq0(sys.argv)
    out_c, txt_c, daily_c, loss_c = _paths_for_eq0(eq0)

    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = last - 365 * bt.DAY_MS
    maps = _trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps_all if t0 <= t <= last]
    rng = (
        f"{datetime.fromtimestamp(stamps[0]/1000,BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1]/1000,BJ):%Y-%m-%d}"
    )
    print(
        f"last1y hours={len(stamps)} insts={len(maps)} range={rng} eq0={eq0}",
        flush=True,
    )

    # --- compound (no topup): reuse daily if present ---
    if analyze_only and daily_c.exists():
        daily = _load_daily_csv(daily_c)
        last_d = daily[-1]
        active = _active_daily(daily)
        peak = max(float(d.get("peak") or 0) for d in daily)
        min_mtm = min(float(d.get("min_mtm") or 1e18) for d in daily)
        n_enter = sum(int(d.get("n_enter") or 0) for d in daily)
        n_tp = sum(int(d.get("n_tp") or 0) for d in daily)
        n_sl = sum(int(d.get("n_sl") or 0) for d in daily)
        n_mh = sum(int(d.get("n_maxhold") or 0) for d in daily)
        eq_end = float(last_d.get("mtm") or last_d.get("eq") or 0)
        slim = {
            "sizing": f"COMPOUND eq*0.95/8 seed{eq0:g} no topup",
            "pnl": round(eq_end - float(eq0), 2),
            "equity_end": eq_end,
            "dd": float(last_d.get("dd") or 0),
            "min_eq": min_mtm,
            "peak": peak,
            "n_enter": n_enter,
            "n_tp": n_tp,
            "n_sl": n_sl,
            "n_maxhold": n_mh,
            "win_exit_pct": round(100.0 * n_tp / max(1, n_tp + n_sl + n_mh), 1),
            "range": rng,
            "blew": eq_end < 50,
            "last_active_day": active[-1]["day"] if active else None,
            "topup_sum": 0.0,
            "from_cached_daily": True,
            "equity0": eq0,
        }
        loss_rep = _analyze_loss_days(active, maps)
        loss_c.write_text(json.dumps(loss_rep, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_report(
            slim=slim,
            loss_rep=loss_rep,
            out=out_c,
            txt=txt_c,
            daily_path=daily_c,
            title=f"live_8slot_hold18_last1y COMPOUND eq0={eq0:g}",
        )
    elif run_compound:
        print(f"run COMPOUND eq0={eq0:g} no topup…", flush=True)
        intrabar = IntraBarResolver(offline=False, keep_from_ms=int(t0), http_workers=1)
        r = _run_one(
            maps, stamps, topup=0.0, daily_path=daily_c, intrabar=intrabar, eq0=eq0
        )
        daily = list(r.get("daily") or [])
        active = _active_daily(daily)
        slim = {
            "sizing": f"COMPOUND eq*0.95/8 seed{eq0:g} no topup",
            "pnl": r.get("pnl"),
            "equity_end": r.get("equity_end"),
            "dd": r.get("dd"),
            "min_eq": r.get("min_eq"),
            "peak": max((float(d.get("peak") or 0) for d in daily), default=0),
            "n_enter": r.get("n_enter"),
            "n_tp": r.get("n_tp"),
            "n_sl": r.get("n_sl"),
            "n_maxhold": r.get("n_maxhold"),
            "win_exit_pct": r.get("win_exit_pct"),
            "range": r.get("range") or rng,
            "blew": r.get("blew"),
            "last_active_day": active[-1]["day"] if active else None,
            "topup_sum": r.get("topup_sum") or 0,
            "n_skip_sl_cool": r.get("n_skip_sl_cool"),
            "equity0": eq0,
        }
        loss_rep = _analyze_loss_days(active, maps)
        loss_c.write_text(json.dumps(loss_rep, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_report(
            slim=slim,
            loss_rep=loss_rep,
            out=out_c,
            txt=txt_c,
            daily_path=daily_c,
            title=f"live_8slot_hold18_last1y COMPOUND eq0={eq0:g}",
        )

    if do_topup:
        print("run TOPUP500…", flush=True)
        intrabar = IntraBarResolver(offline=False, keep_from_ms=int(t0), http_workers=1)
        r = _run_one(maps, stamps, topup=500.0, daily_path=DAILY_TOP, intrabar=intrabar, eq0=eq0)
        daily = list(r.get("daily") or [])
        active = daily  # topup keeps trading
        slim = {
            "sizing": f"COMPOUND eq*0.95/8 seed{eq0:g} + day-end topup-to-500",
            "pnl": r.get("pnl"),
            "equity_end": r.get("equity_end"),
            "dd": r.get("dd"),
            "min_eq": r.get("min_eq"),
            "peak": max((float(d.get("peak") or 0) for d in daily), default=0),
            "n_enter": r.get("n_enter"),
            "n_tp": r.get("n_tp"),
            "n_sl": r.get("n_sl"),
            "n_maxhold": r.get("n_maxhold"),
            "win_exit_pct": r.get("win_exit_pct"),
            "range": r.get("range") or rng,
            "blew": r.get("blew"),
            "topup_sum": r.get("topup_sum"),
            "n_topup": r.get("n_topup"),
            "n_skip_sl_cool": r.get("n_skip_sl_cool"),
            "equity0": eq0,
        }
        loss_top = _analyze_loss_days(active, maps)
        LOSS_TOP = ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_topup500_loss.json"
        LOSS_TOP.write_text(json.dumps(loss_top, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_report(
            slim=slim,
            loss_rep=loss_top,
            out=OUT_TOP,
            txt=TXT_TOP,
            daily_path=DAILY_TOP,
            title="live_8slot_hold18_last1y TOPUP500",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
