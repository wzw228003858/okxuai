#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网复利+cool：全量 USDT 永续宇宙 · 按自然年每日权益。"""
from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

# www.okx.com SSL broken here; okx.com 301→www. Use cab mirror.
import os

os.environ["OKX_BASE_URL"] = "https://www.okx.cab"
# force line-buffered logs under Tee-Object / pipes
try:
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    sys.stderr.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
except Exception:
    pass

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
import okxuai.history as hist  # noqa: E402
from okxuai.history import extend_stored_candles, load_stored_candles  # noqa: E402

# .env may reset OKX_BASE_URL to www.okx.com (SSL broken here) — pin forever
os.environ["OKX_BASE_URL"] = "https://www.okx.cab"
hist.okx_base_url = lambda: "https://www.okx.cab"  # type: ignore[assignment]

_orig_tip = hist.fetch_tip_candles


def _fast_tip(*args, **kwargs):
    kwargs.setdefault("max_retries", 2)
    kwargs.setdefault("timeout", 8.0)
    return _orig_tip(*args, **kwargs)


hist.fetch_tip_candles = _fast_tip  # type: ignore[assignment]

BJ = timezone(timedelta(hours=8))
OUT_DIR = ROOT / "runs" / "bt_flows" / "yearly_daily_all"
OUT_TXT = ROOT / "runs" / "bt_flows" / "yearly_daily_all.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "yearly_daily_all.json"
UNI_JSON = ROOT / "runs" / "universe_all_usdt_swap.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
TARGET_DAYS = 1700.0
MIN_BARS = 200
WORKERS = 2
LEV_TOKENS = ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")
MAX_TRIES = 3


def fetch_all_usdt_swap() -> list[dict]:
    if UNI_JSON.exists():
        try:
            cached = json.loads(UNI_JSON.read_text(encoding="utf-8"))
            items = list(cached.get("instruments") or [])
            if len(items) >= 100:
                print(f"using cached universe n={len(items)} from {UNI_JSON}", flush=True)
                return items
        except Exception:
            pass
    last_err: Exception | None = None
    for attempt in range(1, 6):
        try:
            r = requests.get(
                "https://www.okx.com/api/v5/public/instruments",
                params={"instType": "SWAP"},
                timeout=60,
            )
            r.raise_for_status()
            j = r.json()
            if str(j.get("code")) != "0":
                raise RuntimeError(j)
            out = []
            for x in j.get("data") or []:
                inst = str(x.get("instId") or "")
                if not inst.endswith("-USDT-SWAP"):
                    continue
                if str(x.get("state") or "") != "live":
                    continue
                base = inst.split("-")[0]
                if any(t in base for t in LEV_TOKENS):
                    continue
                list_ms = int(x.get("listTime") or 0)
                out.append({"instId": inst, "listTime": list_ms})
            out.sort(key=lambda z: z["instId"])
            return out
        except Exception as e:
            last_err = e
            wait = min(5 * attempt, 30)
            print(f"instruments fetch try={attempt} fail: {e}; sleep {wait}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"instruments fetch failed: {last_err}")


def target_days_for(list_ms: int) -> float:
    if list_ms <= 0:
        return TARGET_DAYS
    age_d = max(7.0, (time.time() * 1000 - list_ms) / 86_400_000 + 3.0)
    return float(min(TARGET_DAYS, age_d))


def already_ok(inst: str, days: float) -> tuple[bool, int, str]:
    rows = load_stored_candles(inst, "1H")
    if not rows:
        return False, 0, ""
    need = max(100, int(days * 24))
    oldest = int(rows[0][0])
    newest = int(rows[-1][0])
    target_after = int(time.time() * 1000) - int(days * 86_400_000)
    # accept if long enough OR covers listing window; tip within ~3d is fine for BT
    tip_ok = (time.time() * 1000 - newest) < 3 * 86_400_000
    cover_ok = oldest <= target_after + 3_600_000 or len(rows) >= need * 0.95
    if tip_ok and cover_ok:
        lo = datetime.fromtimestamp(oldest / 1000, tz=BJ).date()
        hi = datetime.fromtimestamp(newest / 1000, tz=BJ).date()
        return True, len(rows), f"SKIP n={len(rows)} {lo}→{hi} days_target={days:.0f}"
    return False, len(rows), ""


def lean_fetch(inst: str, days: float) -> list[list[str]]:
    """History-only backfill; tip is best-effort and never blocks long."""
    after_ms = int(time.time() * 1000) - int(days * 86_400_000)
    stored = load_stored_candles(inst, "1H")
    if stored:
        return extend_stored_candles(inst, "1H", target_days=days, pause=0.08) or stored
    rows = hist.fetch_history_candles(
        inst, "1H", after_ms=after_ms, pause=0.08, max_retries=4
    )
    try:
        tip = hist.fetch_tip_candles(inst, "1H", limit=100, max_retries=1, timeout=6.0)
        rows = hist.merge_by_ts(rows, tip)
    except Exception:
        pass
    if rows:
        hist.save_stored_candles(inst, "1H", rows)
    return rows


def backfill_one(item: dict) -> tuple[str, int, str]:
    inst = item["instId"]
    days = target_days_for(int(item.get("listTime") or 0))
    t0 = time.time()
    ok, n0, skip_msg = already_ok(inst, days)
    if ok:
        return inst, n0, f"{skip_msg} ({time.time()-t0:.1f}s)"
    last_err = ""
    for attempt in range(1, MAX_TRIES + 1):
        try:
            rows = lean_fetch(inst, days)
            n = len(rows or [])
            if n:
                lo = datetime.fromtimestamp(int(rows[0][0]) / 1000, tz=BJ).date()
                hi = datetime.fromtimestamp(int(rows[-1][0]) / 1000, tz=BJ).date()
                msg = (
                    f"n={n} {lo}→{hi} days_target={days:.0f} "
                    f"try={attempt} ({time.time()-t0:.1f}s)"
                )
            else:
                msg = f"empty try={attempt} ({time.time()-t0:.1f}s)"
            return inst, n, msg
        except Exception as e:
            last_err = str(e)
            time.sleep(min(1.5 * attempt, 8.0))
            partial = load_stored_candles(inst, "1H")
            if partial and attempt == MAX_TRIES:
                n = len(partial)
                lo = datetime.fromtimestamp(int(partial[0][0]) / 1000, tz=BJ).date()
                hi = datetime.fromtimestamp(int(partial[-1][0]) / 1000, tz=BJ).date()
                return (
                    inst,
                    n,
                    f"PARTIAL n={n} {lo}→{hi} after FAIL {last_err} ({time.time()-t0:.1f}s)",
                )
    return inst, -1, f"FAIL {last_err}"


def backfill_all(items: list[dict]) -> None:
    print(f"backfill {len(items)} instruments workers={WORKERS}…", flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(backfill_one, it) for it in items]
        for fut in as_completed(futs):
            done += 1
            inst, n, msg = fut.result()
            print(f"  [{done}/{len(items)}] {inst}: {msg}", flush=True)


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
    return panel


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def year_bounds(year: int) -> tuple[int, int]:
    t0 = datetime(year, 1, 1, tzinfo=BJ)
    t1 = datetime(year + 1, 1, 1, tzinfo=BJ)
    return int(t0.timestamp() * 1000), int(t1.timestamp() * 1000)


def simulate_year(legs: list[dict], *, year: int) -> dict:
    t0, t1 = year_bounds(year)
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    recent: list[float] = []
    sessions: list[dict] = []
    blew = False

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        if eq < 50:
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "eq_after": round(eq, 4),
                    "n": len(grp),
                    "sl_frac": round(sl_frac, 4),
                    "past5": round(past5, 4),
                }
            )
            continue
        budget = eq * FRAC / N_WIN
        margin = budget / len(grp)
        pnl = 0.0
        for ret in rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "action": "trade",
                "pnl": round(pnl, 4),
                "eq_after": round(eq, 4),
                "n": len(grp),
                "sl_frac": round(sl_frac, 4),
                "past5": None if past5 is None else round(past5, 4),
            }
        )
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    by_day_sess: dict[str, list] = defaultdict(list)
    for s in sessions:
        by_day_sess[s["day"]].append(s)

    d0 = datetime(year, 1, 1, tzinfo=BJ).date()
    d1 = datetime(year + 1, 1, 1, tzinfo=BJ).date()
    today_bj = datetime.now(BJ).date()
    if year == today_bj.year:
        d1 = min(d1, today_bj + timedelta(days=1))

    daily = []
    eq_cursor = float(EQ0)
    cur = d0
    while cur < d1:
        ds = cur.isoformat()
        sess = by_day_sess.get(ds) or []
        day_pnl = sum(float(s["pnl"]) for s in sess)
        n_trade = sum(1 for s in sess if s["action"] == "trade")
        n_skip = sum(1 for s in sess if s["action"] == "cool_skip")
        if sess:
            eq_cursor = float(sess[-1]["eq_after"])
        base = eq_cursor - day_pnl
        daily.append(
            {
                "day": ds,
                "pnl": round(day_pnl, 4),
                "eq_close": round(eq_cursor, 4),
                "n_trade": n_trade,
                "n_cool_skip": n_skip,
                "chg_pct": round(day_pnl / base * 100, 4) if base > 1e-9 else 0.0,
            }
        )
        if blew and eq_cursor <= 0:
            cur += timedelta(days=1)
            while cur < d1:
                daily.append(
                    {
                        "day": cur.isoformat(),
                        "pnl": 0.0,
                        "eq_close": 0.0,
                        "n_trade": 0,
                        "n_cool_skip": 0,
                        "chg_pct": 0.0,
                    }
                )
                cur += timedelta(days=1)
            break
        cur += timedelta(days=1)

    return {
        "year": year,
        "start": d0.isoformat(),
        "end_exclusive": d1.isoformat(),
        "equity0": EQ0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "blew": blew,
        "n_legs": len(wlegs),
        "n_trade_sessions": sum(1 for s in sessions if s["action"] == "trade"),
        "n_cool_skip": sum(1 for s in sessions if s["action"] == "cool_skip"),
        "daily": daily,
    }


def main() -> int:
    skip_fetch = "--skip-fetch" in sys.argv
    items = fetch_all_usdt_swap()
    uni = [x["instId"] for x in items]
    UNI_JSON.parent.mkdir(parents=True, exist_ok=True)
    UNI_JSON.write_text(
        json.dumps({"n": len(uni), "instruments": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"universe all USDT-SWAP live clean: {len(uni)} → {UNI_JSON}", flush=True)

    if not skip_fetch:
        backfill_all(items)
    else:
        print("skip-fetch: using local candles only", flush=True)

    print("loading panel + legs…", flush=True)
    panel = load_panel(uni)
    print(f"panel with ≥{MIN_BARS} bars: {len(panel)}/{len(uni)}", flush=True)
    legs = build_legs(panel)
    years = sorted({int(x["day"][:4]) for x in legs}) if legs else []
    print(f"legs={len(legs)} years={years}", flush=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    results = []
    lines = [
        "现网实盘复利+cool · 全量USDT永续 · 按自然年每日权益",
        f"universe={len(uni)} panel={len(panel)} eq0={EQ0} 5x SL10% cool≥40% BJ00+01",
        f"每年独立从{EQ0}起步 · CSV: {OUT_DIR}",
        "",
    ]

    for y in years:
        print(f"year {y}…", flush=True)
        r = simulate_year(legs, year=y)
        results.append(r)
        csv_path = OUT_DIR / f"{y}.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            f.write("day,pnl,eq_close,chg_pct,n_trade,n_cool_skip\n")
            for row in r["daily"]:
                f.write(
                    f"{row['day']},{row['pnl']},{row['eq_close']},{row['chg_pct']},"
                    f"{row['n_trade']},{row['n_cool_skip']}\n"
                )
        lines.append(
            f"===== {y}年 | 期末={r['equity_end']:.2f} pnl={r['pnl']:+.2f} "
            f"DD={r['dd']}% min={r['min_eq']:.2f} tr={r['n_trade_sessions']} "
            f"skip={r['n_cool_skip']} days={len(r['daily'])} legs={r['n_legs']} ====="
        )
        lines.append("day,pnl,eq_close,chg_pct%,n_trade,n_cool_skip")
        for row in r["daily"]:
            lines.append(
                f"{row['day']},{row['pnl']:.4f},{row['eq_close']:.4f},"
                f"{row['chg_pct']:.4f},{row['n_trade']},{row['n_cool_skip']}"
            )
        lines.append("")

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "equity0": EQ0,
                "universe_n": len(uni),
                "panel_n": len(panel),
                "years": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    for y in years:
        print(f"  {OUT_DIR / f'{y}.csv'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
