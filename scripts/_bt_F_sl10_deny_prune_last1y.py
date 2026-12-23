#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prune deny_useless_like under live anytime-8slot last1y (compound).

Train/val split (no random12):
  H1 = first ~182d of last1y → decide KEEP vs RELEASE per name
    (deny-OFF live rules: keep banned only if n>=5 and pnl<0)
  H2 = rest of last1y → OOS check OFF / ON_full36 / ON_pruned
  full last1y → same three for overall table

Parity: max_slots=8 TP3/SL10 hold18 melt17 displace ON SL cool1h
entry_block_last=480 min_list_age=30 min_vol=2e6 Top5 顺延 compound eq*0.95/8.
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
MIN_VOL = float(os.environ.get("BT_MIN_VOL") or 2e6)
COARSE = os.environ.get("BT_COARSE", "1").strip().lower() in {"1", "true", "yes", "on"}
H1_DAYS = int(os.environ.get("BT_DENY_H1_DAYS") or 182)
APPLY = os.environ.get("BT_DENY_APPLY", "1").strip().lower() in {"1", "true", "yes", "on"}

FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = "F_sl10_deny_prune_last1y_" + ("coarse" if COARSE else "intrabar")
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_WORKER: dict = {}


def _load_deny_insts() -> list[str]:
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    insts = list(raw.get("instruments") or [])
    if not insts:
        for b in raw.get("bases") or []:
            insts.append(f"{str(b).strip().upper()}-USDT-SWAP")
    return sorted({str(x) for x in insts if x})


def _init(keep_ms: int, last_ms: int) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = MIN_VOL
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    bt.TOP_N = 5
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = None
    if not COARSE:
        from bt_intrabar import IntraBarResolver  # noqa: WPS433

        ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
        ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _run(deny: set[str], t0: int, t1: int) -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
    ib = _WORKER["intrabar"]
    gc.collect()
    if len(stamps) < 48:
        return {"pnl": 0.0, "dd": 0.0, "blew": True, "n_enter": 0, "error": "short"}
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(deny),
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
        entry_block_last_sec=480,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        min_list_age_days=30.0,
        board_rank_h=24,
        board_refresh="hour",
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(a6.SL_BOOK_MARGIN),
    )
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "n_skip_displace": r.get("n_skip_displace"),
        "n_day_melt": r.get("n_day_melt"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "inst_stats": r.get("inst_stats") or {},
    }


def _job(args: tuple) -> dict:
    label, deny_list, t0, t1 = args
    row = _run(set(deny_list), t0, t1)
    row.update(
        {
            "label": label,
            "deny_on": bool(deny_list),
            "n_deny": len(deny_list),
        }
    )
    # Drop bulky stats unless needed for prune (H1_OFF)
    if label != "H1_OFF":
        row.pop("inst_stats", None)
    return row


def _workers(n_jobs: int) -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_jobs))
        except ValueError:
            pass
    return max(1, min(16, cpu - 2, n_jobs))


def _f(x: dict, k: str, default: float = 0.0) -> float:
    try:
        v = x.get(k)
        return float(v if v is not None else default)
    except Exception:
        return float(default)


def _prune_from_h1_off(deny: list[str], inst_stats: dict) -> tuple[list[str], list[dict]]:
    """Keep banned only if under live H1 deny-OFF: n>=5 and pnl<0."""
    keep: list[str] = []
    rows: list[dict] = []
    for inst in deny:
        st = (inst_stats or {}).get(inst) or {}
        n = int(st.get("n") or 0)
        pnl = float(st.get("pnl") or 0.0)
        n_sl = int(st.get("n_sl") or 0)
        n_tp = int(st.get("n_tp") or 0)
        n_win = int(st.get("n_win") or 0)
        win_pct = (n_win / n * 100.0) if n else 0.0
        avg_pnl = (pnl / n) if n else 0.0
        action = "KEEP" if (n >= 5 and pnl < 0) else "RELEASE"
        if action == "KEEP":
            keep.append(inst)
        rows.append(
            {
                "inst": inst,
                "base": inst.split("-")[0],
                "n": n,
                "pnl": round(pnl, 2),
                "avg_pnl": round(avg_pnl, 4),
                "n_tp": n_tp,
                "n_sl": n_sl,
                "win_pct": round(win_pct, 1),
                "action": action,
                "rule": "KEEP iff H1 live deny-OFF n>=5 and pnl<0",
            }
        )
    rows.sort(key=lambda r: (r["action"] != "RELEASE", r["pnl"]))
    return sorted(keep), rows


def _run_pool(jobs: list[tuple], keep_ms: int, last_ms: int) -> dict[str, dict]:
    workers = _workers(len(jobs))
    print(f"jobs={len(jobs)} workers={workers}", flush=True)
    by: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(_job, j): j[0] for j in jobs}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                row = {"label": lab, "error": str(e), "blew": True, "pnl": 0.0}
            by[str(row.get("label") or lab)] = row
            print(
                f"  done {row.get('label')} pnl={row.get('pnl')} "
                f"eq={row.get('equity_end')} dd={row.get('dd')} "
                f"enter={row.get('n_enter')} deny_n={row.get('n_deny')} "
                f"blew={row.get('blew')}",
                flush=True,
            )
    return by


def _apply_deny_file(keep_insts: list[str], prune_rows: list[dict], meta: dict) -> None:
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    keep_set = set(keep_insts)
    bases = [i.split("-")[0] for i in keep_insts]
    released = [r["base"] for r in prune_rows if r["action"] == "RELEASE"]
    bak = DENY_PATH.with_suffix(".json.bak_pre_prune")
    if not bak.exists():
        bak.write_text(DENY_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    out = dict(raw)
    out["updated"] = datetime.now(BJ).strftime("%Y-%m-%d")
    out["n"] = len(bases)
    out["bases"] = bases
    out["instruments"] = keep_insts
    out["prune"] = {
        "method": "live anytime-8slot H1 deny-OFF attribution",
        "rule": "KEEP iff n>=5 and pnl<0 on H1; else RELEASE",
        "released_bases": released,
        "kept_n": len(bases),
        "released_n": len(released),
        **meta,
    }
    # Keep stats only for remaining bases when present
    old_stats = list(raw.get("stats") or [])
    if old_stats:
        keep_b = set(bases)
        out["stats"] = [s for s in old_stats if str(s.get("base") or "") in keep_b]
    DENY_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Mirror deny_skip note in recommend if present
    rec_path = ROOT / "runs" / "recommend_F_sl10.json"
    if rec_path.exists():
        try:
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            ds = rec.get("deny_skip") if isinstance(rec.get("deny_skip"), dict) else {}
            ds = dict(ds)
            ds["file"] = "deny_useless_like.json"
            ds["enabled"] = True
            ds["note"] = (
                f"{out['updated']}: pruned under live anytime-8slot H1 "
                f"(keep n>=5 & pnl<0). n={len(bases)} "
                f"released={','.join(released) or '-'}."
            )
            rec["deny_skip"] = ds
            rec["deny_skip_enabled"] = True
            rec["deny_file"] = "deny_useless_like.json"
            rec_path.write_text(
                json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except Exception as e:
            print(f"warn: recommend update failed: {e}", flush=True)


def main() -> int:
    deny = _load_deny_insts()
    FLOW.mkdir(parents=True, exist_ok=True)

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t_last1y = int(last - 365 * bt.DAY_MS)
    t_h1_end = int(t_last1y + H1_DAYS * bt.DAY_MS)
    if t_h1_end >= last - 30 * bt.DAY_MS:
        t_h1_end = int(t_last1y + (last - t_last1y) // 2)
    keep = t_last1y - bt.DAY_MS
    del maps, stamps_all
    gc.collect()

    def _rng(a: int, b: int) -> str:
        return (
            f"{datetime.fromtimestamp(a / 1000, BJ):%Y-%m-%d}"
            f" → {datetime.fromtimestamp(b / 1000, BJ):%Y-%m-%d}"
        )

    rng_all = _rng(t_last1y, last)
    rng_h1 = _rng(t_last1y, t_h1_end)
    rng_h2 = _rng(t_h1_end, last)

    print(
        f"window=last1y {rng_all} | H1(train) {rng_h1} | H2(oos) {rng_h2}",
        flush=True,
    )
    print(
        f"deny_file={DENY_PATH.name} n_deny={len(deny)} min_vol={MIN_VOL} "
        f"coarse={COARSE} eq0={EQ0} slots={MAX_SLOTS} apply={APPLY}",
        flush=True,
    )
    print(
        "parity: load_panel_wide; Top5 deny/|r|≥30%顺延; "
        "8slot TP3/SL10 hold18 melt17 displace; compound; "
        + ("coarse SL-before-TP" if COARSE else "intrabar"),
        flush=True,
    )

    # Wave 1: attribution + baselines (full36)
    wave1 = [
        ("H1_OFF", [], t_last1y, t_h1_end),
        ("H1_ON_full", deny, t_last1y, t_h1_end),
        ("L1Y_OFF", [], t_last1y, last + bt.HOUR_MS),
        ("L1Y_ON_full", deny, t_last1y, last + bt.HOUR_MS),
        ("H2_OFF", [], t_h1_end, last + bt.HOUR_MS),
        ("H2_ON_full", deny, t_h1_end, last + bt.HOUR_MS),
    ]
    by = _run_pool(wave1, keep, last)

    h1_off = by.get("H1_OFF") or {}
    keep_insts, prune_rows = _prune_from_h1_off(deny, h1_off.get("inst_stats") or {})
    released = [r["base"] for r in prune_rows if r["action"] == "RELEASE"]
    print(
        f"prune: keep={len(keep_insts)} release={len(released)} "
        f"→ {', '.join(released) or '(none)'}",
        flush=True,
    )

    # Wave 2: pruned deny on H2 + last1y
    wave2 = [
        ("H2_ON_pruned", keep_insts, t_h1_end, last + bt.HOUR_MS),
        ("L1Y_ON_pruned", keep_insts, t_last1y, last + bt.HOUR_MS),
        ("H1_ON_pruned", keep_insts, t_last1y, t_h1_end),
    ]
    by.update(_run_pool(wave2, keep, last))

    def _line(lab: str) -> str:
        r = by.get(lab) or {}
        return (
            f"{lab:<14} {_f(r,'pnl'):+10.2f} {_f(r,'equity_end'):10.2f} "
            f"{_f(r,'ret_pct'):+7.1f}% {_f(r,'dd'):6.1f}% "
            f"{int(_f(r,'n_enter')):6d} {int(_f(r,'n_tp')):5d} "
            f"{int(_f(r,'n_sl')):5d} {int(r.get('n_deny') or 0):5d} "
            f"{str(bool(r.get('blew'))):>5}"
        )

    report = {
        "parity": {
            "aligned": [
                "universe=load_panel_wide",
                "window=last1y; H1 train / H2 oos split",
                "sizing=compound eq*0.95/8",
                "8slot TP3/SL10 hold18 melt17 displace ON",
                f"min_vol={MIN_VOL} Top5 顺延 min_list_age=30d",
            ],
            "approx": [
                "BT board=1H open24 (live=ticker freeze)",
                ("coarse 1H SL-before-TP" if COARSE else "intrabar offline"),
                "prune uses H1 deny-OFF per-inst pnl (portfolio interaction approx)",
            ],
        },
        "windows": {"last1y": rng_all, "H1": rng_h1, "H2": rng_h2},
        "t0": t_last1y,
        "t_h1_end": t_h1_end,
        "t1": last,
        "eq0": EQ0,
        "min_vol": MIN_VOL,
        "coarse": COARSE,
        "deny_before_n": len(deny),
        "deny_before": [x.split("-")[0] for x in deny],
        "deny_after_n": len(keep_insts),
        "deny_after": [x.split("-")[0] for x in keep_insts],
        "released": released,
        "prune_rows": prune_rows,
        "rows": {k: {kk: vv for kk, vv in v.items() if kk != "inst_stats"} for k, v in by.items()},
        "applied": False,
    }

    if APPLY and keep_insts != deny:
        _apply_deny_file(
            keep_insts,
            prune_rows,
            {
                "H1": rng_h1,
                "H2": rng_h2,
                "last1y": rng_all,
                "coarse": COARSE,
                "min_vol": MIN_VOL,
            },
        )
        report["applied"] = True
        print(f"applied deny → n={len(keep_insts)} (bak=deny_useless_like.json.bak_pre_prune)", flush=True)
    elif APPLY and keep_insts == deny:
        print("no names released; deny file unchanged", flush=True)
    else:
        print("BT_DENY_APPLY=0 → dry run, deny file not written", flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"F_sl10 deny prune · last1y live anytime-8slot · {rng_all}",
        f"H1(train)={rng_h1}  H2(oos)={rng_h2}",
        f"eq0={EQ0} min_vol={MIN_VOL} coarse={COARSE} before={len(deny)} after={len(keep_insts)}",
        f"released: {', '.join(released) or '(none)'}",
        f"kept: {', '.join(x.split('-')[0] for x in keep_insts) or '(none)'}",
        "",
        f"{'label':<14} {'pnl':>10} {'eq_end':>10} {'ret%':>8} {'dd%':>7} "
        f"{'enter':>6} {'tp':>5} {'sl':>5} {'deny':>5} {'blew':>5}",
        "-" * 88,
    ]
    for lab in (
        "H1_OFF",
        "H1_ON_full",
        "H1_ON_pruned",
        "H2_OFF",
        "H2_ON_full",
        "H2_ON_pruned",
        "L1Y_OFF",
        "L1Y_ON_full",
        "L1Y_ON_pruned",
    ):
        lines.append(_line(lab))
    lines += ["", "per-name H1 (deny-OFF):"]
    for r in prune_rows:
        lines.append(
            f"  {r['action']:<7} {r['base']:<12} n={r['n']:<4} "
            f"pnl={r['pnl']:+.1f} win={r['win_pct']:.0f}% sl={r['n_sl']} tp={r['n_tp']}"
        )
    h2_off = _f(by.get("H2_OFF") or {}, "pnl")
    h2_full = _f(by.get("H2_ON_full") or {}, "pnl")
    h2_pr = _f(by.get("H2_ON_pruned") or {}, "pnl")
    l_off = _f(by.get("L1Y_OFF") or {}, "pnl")
    l_full = _f(by.get("L1Y_ON_full") or {}, "pnl")
    l_pr = _f(by.get("L1Y_ON_pruned") or {}, "pnl")
    lines += [
        "",
        f"H2 OOS: pruned−full={h2_pr - h2_full:+.1f}  pruned−off={h2_pr - h2_off:+.1f}  full−off={h2_full - h2_off:+.1f}",
        f"L1Y:    pruned−full={l_pr - l_full:+.1f}  pruned−off={l_pr - l_off:+.1f}  full−off={l_full - l_off:+.1f}",
        f"applied={report['applied']} wrote {OUT}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("utf-8", errors="replace").decode("ascii", errors="replace"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
