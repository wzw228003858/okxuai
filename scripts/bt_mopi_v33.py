#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI: 三币磨皮 v3.3 短窗回测（1H 主路径，开仓/TP/SL 下钻至 1m）。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from okxuai.funding import funding_index, load_stored_funding  # noqa: E402
from okxuai.history import (  # noqa: E402
    ensure_candles,
    extend_stored_candles,
    load_stored_candles,
)
from okxuai.mopi_v33.candles_util import (  # noqa: E402
    aggregate_4h_from_1h,
    slice_candles_window,
)
from okxuai.mopi_v33.engine import run_backtest  # noqa: E402
from okxuai.mopi_v33.params import load_params  # noqa: E402
from okxuai.mopi_v33.report import summarize  # noqa: E402

BJ = timezone(timedelta(hours=8))


def _parse_ms(s: str) -> int:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if "T" in s:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _print_day(row: dict) -> None:
    ts = int(row.get("ts") or 0)
    day = datetime.fromtimestamp(ts / 1000.0, BJ).strftime("%Y-%m-%d")
    i = int(row.get("day_i") or 0)
    n = int(row.get("n_days") or 0)
    pct = (100.0 * i / n) if n else 0.0
    day_pnl = float(row.get("day_pnl") or 0.0)
    print(
        f"[{i}/{n} {pct:5.1f}%] {day}  "
        f"eq={row.get('equity')}  day={day_pnl:+.4f}  "
        f"ret={row.get('ret_pct')}%  dd={row.get('dd_pct')}%  "
        f"ent={row.get('n_entries')} sl={row.get('n_sl')} "
        f"tp={int(row.get('n_tp1') or 0)+int(row.get('n_tp2') or 0)} "
        f"flat={row.get('n_flat')}  "
        f"pos={row.get('n_pos')} work={row.get('n_working')}",
        flush=True,
    )


def _ensure_inst(inst: str, *, warm_1m: bool, start_ms: int, end_ms: int) -> None:
    ensure_candles(inst, "1H", limit=300, refresh_tip=False)
    try:
        ensure_candles(inst, "4H", limit=300, refresh_tip=False)
    except Exception:
        pass
    days = max(14.0, (end_ms - start_ms) / 86_400_000 + 3.0)
    # Mid TFs used for dual-touch drill — cover full BT window (was capped 60d).
    for bar in ("30m", "15m", "5m"):
        try:
            extend_stored_candles(inst, bar, target_days=days, pause=0.04)
        except Exception as e:
            print(f"warn {bar} extend {inst}: {e}", flush=True)
    if not warm_1m:
        return
    try:
        extend_stored_candles(inst, "1m", target_days=days, pause=0.05)
    except Exception as e:
        print(f"warn 1m extend {inst}: {e}", flush=True)
        try:
            ensure_candles(inst, "1m", limit=300, refresh_tip=True)
        except Exception as e2:
            print(f"warn 1m ensure {inst}: {e2}", flush=True)


def _load_funding(
    insts: tuple[str, ...],
    *,
    start_ms: int,
    end_ms: int,
    offline: bool = False,
) -> dict[str, list[tuple[int, float]]]:
    out: dict[str, list[tuple[int, float]]] = {}
    # Cover BT window (+pad); OKX funding ~3/day so ~400d ≈ 1200 rows.
    need_days = max(90.0, (end_ms - start_ms) / 86_400_000 + 14.0)
    for inst in insts:
        rows = load_stored_funding(inst) or []
        idx = funding_index(rows)
        need_tip = (not idx) or idx[-1][0] < end_ms - 86_400_000
        need_hist = (not idx) or idx[0][0] > start_ms - 86_400_000
        if (need_tip or need_hist) and not offline:
            try:
                from okxuai.funding import extend_stored_funding

                rows = (
                    extend_stored_funding(inst, target_days=need_days, pause=0.04)
                    or rows
                )
                idx = funding_index(rows)
            except Exception as e:
                print(f"warn funding extend {inst}: {e}", flush=True)
        elif offline and (need_tip or need_hist):
            print(
                f"  funding {inst}: offline skip extend "
                f"(local n={len(idx)}; tip/hist may be short)",
                flush=True,
            )
        out[inst] = idx
        first = idx[0][0] if idx else 0
        last = idx[-1][0] if idx else 0
        print(
            f"  funding {inst}: {len(idx)} rows first_ms={first} last_ms={last}",
            flush=True,
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description="mopi v3.3 short-window BT (1H path; entry/TP/SL drill to 1m)"
    )
    ap.add_argument("--start", required=True, help="UTC YYYY-MM-DD or ms")
    ap.add_argument("--end", required=True, help="UTC YYYY-MM-DD or ms")
    ap.add_argument("--seed", type=float, default=None)
    ap.add_argument("--params", default=None)
    ap.add_argument(
        "--no-1m-warm",
        action="store_true",
        help="skip warming local 1m cache (drill still uses disk 1m if present)",
    )
    ap.add_argument("--skip-ensure", action="store_true")
    ap.add_argument("--no-funding", action="store_true")
    ap.add_argument(
        "--no-progress",
        action="store_true",
        help="disable per-day equity progress lines",
    )
    ap.add_argument(
        "--no-fast",
        action="store_true",
        help="full mid-TF drill 30m→15m→5m→1m (slower; default is 1H→1m when 1m loaded)",
    )
    ap.add_argument(
        "--out",
        default=str(ROOT / "runs" / "bt_mopi_v33_smoke.json"),
    )
    args = ap.parse_args()

    start_ms = _parse_ms(args.start)
    end_ms = _parse_ms(args.end)
    if end_ms <= start_ms:
        print("end must be > start", file=sys.stderr)
        return 2

    params = load_params(args.params)
    if args.seed is not None:
        from dataclasses import replace

        params = replace(params, seed_equity=float(args.seed))

    warm_1m = not args.no_1m_warm
    if not args.skip_ensure:
        for inst in params.universe:
            print(f"ensure {inst} ...", flush=True)
            _ensure_inst(inst, warm_1m=warm_1m, start_ms=start_ms, end_ms=end_ms)

    c1h: dict[str, list] = {}
    c1m: dict[str, list] = {}
    c4h: dict[str, list] = {}
    for inst in params.universe:
        rows = load_stored_candles(inst, "1H") or []
        c1h[inst] = rows
        raw4 = load_stored_candles(inst, "4H") or []
        c4h[inst] = raw4 if raw4 else aggregate_4h_from_1h(rows)
        raw_1m = load_stored_candles(inst, "1m") or []
        # Keep only BT window ±3d/±1d — full multi-year 1m is too heavy.
        c1m[inst] = slice_candles_window(raw_1m, start_ms, end_ms)
        print(
            f"  {inst}: 1H={len(rows)} 4H={len(c4h[inst])} "
            f"1m={len(c1m[inst])}/{len(raw_1m)} (windowed)",
            flush=True,
        )

    print("path=1H; entry/TP/SL drill → 1m", flush=True)

    funding = (
        None
        if args.no_funding
        else _load_funding(
            params.universe,
            start_ms=start_ms,
            end_ms=end_ms,
            offline=bool(args.skip_ensure),
        )
    )

    on_day = None if args.no_progress else _print_day
    if on_day is not None:
        print("progress: one line per BJ 08:20 day", flush=True)
    fast = not bool(args.no_fast)
    print(f"fast_drill={'1H->1m' if fast else '30m->15m->5m->1m'}", flush=True)

    res = run_backtest(
        start_ms=start_ms,
        end_ms=end_ms,
        candles_1h=c1h,
        candles_1m=c1m or None,
        candles_4h=c4h,
        funding_rates=funding,
        params=params,
        offline=False,
        on_day=on_day,
        fast=fast,
    )
    out = {
        "strategy": "mopi_v33",
        "path_bar": "1H",
        "drill_to": "1m",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "seed_equity": res.equity_start,
        "equity_end": res.equity_end,
        "pnl": round(res.equity_end - res.equity_start, 4),
        "ret_pct": round(
            (res.equity_end / res.equity_start - 1.0) * 100.0 if res.equity_start else 0.0,
            4,
        ),
        "max_dd_pct": round(res.max_dd * 100.0, 4),
        "max_dd_mtm_pct": round(res.max_dd_mtm * 100.0, 4),
        "n_entries": res.n_entries,
        "n_tp1": res.n_tp1,
        "n_tp2": res.n_tp2,
        "n_sl": res.n_sl,
        "n_flat": res.n_flat,
        "parity": res.parity,
        "daily": res.daily,
        "trades": res.trades,
        "note": "1H coarse path; limit/TP/SL drill 30m→…→1m",
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

    try:
        print(summarize(out), flush=True)
    except UnicodeEncodeError:
        print(summarize(out).encode("utf-8", "replace").decode("ascii", "replace"), flush=True)
    print("wrote", out_path, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
