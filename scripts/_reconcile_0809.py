#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Re-backtest 2026-08-09 after refreshing candles; reconcile vs live fills."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402
from okxuai.client import OkxClient  # noqa: E402
import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
import os
from dotenv import load_dotenv
from okxuai.paths import app_root

BJ = timezone(timedelta(hours=8))
DAY = "2026-08-09"
INSTS = ["H-USDT-SWAP", "ALLO-USDT-SWAP", "ESP-USDT-SWAP"]
OUT = ROOT / "runs" / "bt_flows" / "reconcile_2026-08-09.json"

# From live log + sl_commons_esp.json
LIVE = {
    "h00": [
        {"inst": "H-USDT-SWAP", "px": 0.0794, "sz": 19, "sl": 0.08734, "ts": "00:16:55"},
        {"inst": "ALLO-USDT-SWAP", "px": 0.33132, "sz": 47, "sl": 0.36445, "ts": "00:16:56"},
        {"inst": "ESP-USDT-SWAP", "px": 0.06528, "sz": 24, "sl": 0.07181, "ts": "00:16:57"},
    ],
    "h00_add": [
        # 2026-08-09 ~00:59 topup (strategy account dump)
        {"inst": "H-USDT-SWAP", "px": 0.07590, "sz": 36, "sl": 0.08483, "ts": "00:59"},
        {"inst": "ALLO-USDT-SWAP", "px": 0.32427, "sz": 81, "sl": 0.35962, "ts": "00:59"},
        {"inst": "ESP-USDT-SWAP", "px": 0.06478, "sz": 40, "sl": 0.07148, "ts": "00:59"},
    ],
    "h01": [
        {"inst": "H-USDT-SWAP", "px": 0.07582, "sz": 55, "sl": 0.0834, "ts": "01:00:28"},
        {"inst": "ALLO-USDT-SWAP", "px": 0.32393, "sz": 129, "sl": 0.35632, "ts": "01:00:30"},
        {"inst": "ESP-USDT-SWAP", "px": 0.06481, "sz": 64, "sl": 0.07129, "ts": "01:00:31"},
    ],
    "esp_close": {"px": 0.071474, "ts_bj": "17:25", "realized": -86.55},
}


def refresh():
    print("refreshing 1H candles…", flush=True)
    load_dotenv(app_root() / ".env", override=True)
    # tip refresh + enough history so Aug9 path is present
    for inst in INSTS:
        rows = ensure_candles(inst, "1H", limit=400, tip_limit=300, refresh_tip=True)
        n = 0
        hi = lo = None
        for r in rows:
            dt = datetime.fromtimestamp(int(r[0]) / 1000, tz=BJ)
            if dt.strftime("%Y-%m-%d") == DAY:
                n += 1
                h, l = float(r[2]), float(r[3])
                hi = h if hi is None else max(hi, h)
                lo = l if lo is None else min(lo, l)
        print(f"  {inst}: bars_on_{DAY}={n} dayHi={hi} dayLo={lo}", flush=True)


def ct_val(inst: str) -> float:
    load_dotenv(app_root() / ".env", override=True)
    try:
        c = OkxClient(
            os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "",
            os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "",
            os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "",
            base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
            demo=False,
        )
        meta = c.get_instrument(inst)
        return float(meta.get("ctVal") or 1)
    except Exception as e:
        print(f"  ctVal fetch {inst}: {e} — fallback guess", flush=True)
        # common linear swap guesses
        # from live notional dump Aug9: H/ESP ~100, ALLO ~10
        return {"H-USDT-SWAP": 100.0, "ALLO-USDT-SWAP": 10.0, "ESP-USDT-SWAP": 100.0}.get(inst, 1.0)


def path_from_entry(inst: str, entry_ts_ms: int, end_ts_ms: int):
    rows = load_stored_candles(inst, "1H")
    hi = lo = None
    last_c = None
    for r in rows:
        ts = int(r[0])
        if ts < entry_ts_ms - 3600_000:
            continue
        if ts > end_ts_ms:
            break
        h, l, c = float(r[2]), float(r[3]), float(r[4])
        hi = h if hi is None else max(hi, h)
        lo = l if lo is None else min(lo, l)
        last_c = c
    return hi, lo, last_c


def short_pnl(entry: float, exit_px: float, sz: float, ctv: float, fee_rate: float = 0.0005) -> float:
    # linear USDT swap: pnl = sz * ctVal * (entry - exit)
    notional_entry = sz * ctv * entry
    notional_exit = sz * ctv * exit_px
    gross = sz * ctv * (entry - exit_px)
    fee = (notional_entry + notional_exit) * fee_rate
    return gross - fee


def main() -> int:
    refresh()
    ctv = {i: ct_val(i) for i in INSTS}
    print("ctVal:", ctv, flush=True)

    # --- Board rebuild (standard gates) ---
    print("\n=== A) Standard BT board (candle vol, Top3→gate) ===", flush=True)
    panel = d.load_panel()
    std_picks = {}
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs = [x for x in la.legs_topn_then_filter(snaps, h, 3, la.GATES) if x["day"] == DAY]
        std_picks[h] = legs
        print(f"H{h:02d}: {[x['inst'] for x in legs]}")

    # --- Board with vol gate relaxed to match ticker-like (use 5M only / or skip vol) ---
    print("\n=== B) Live-like board (Top3 raw, only abs/disp gates, vol>=5M) ===", flush=True)
    gates2 = dict(la.GATES)
    gates2["min_vol"] = 5e6  # closer to allowing H/ESP if candle vol understates
    live_like = {}
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=5e6)
        # custom: raw top3 then abs+disp only
        rows = []
        for s in snaps:
            dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
            if dt.strftime("%Y-%m-%d") != DAY:
                continue
            items = sorted(s.rets.items(), key=lambda x: x[1])
            if len(items) < 8:
                continue
            vals = list(s.rets.values())
            disp = max(vals) - min(vals)
            if disp < gates2["min_disp"]:
                continue
            for inst, rr in items[:3]:
                ar = abs(rr)
                vol = s.vols.get(inst, 0)
                if ar < gates2["min_abs_ret"] or ar >= gates2["max_abs_ret"]:
                    continue
                if vol < gates2["min_vol"]:
                    continue
                if inst not in s.px:
                    continue
                rows.append(
                    {
                        "inst": inst,
                        "rank_ret": rr,
                        "vol": vol,
                        "o": s.px[inst],
                        "h": s.hi[inst],
                        "l": s.lo[inst],
                        "c": s.exit_px[inst],
                    }
                )
        live_like[h] = rows
        print(f"H{h:02d}: {[(x['inst'], round(x['rank_ret']*100,2), round(x['vol']/1e6,1)) for x in rows]}")

    # --- Replay live fills on refreshed candles ---
    print("\n=== C) Replay LIVE fills on refreshed 1H path ===", flush=True)
    # hold windows
    h00_end = int(datetime(2026, 8, 10, 0, 0, tzinfo=BJ).timestamp() * 1000)
    h01_end = int(datetime(2026, 8, 10, 1, 0, tzinfo=BJ).timestamp() * 1000)
    esp_sl_ts = int(datetime(2026, 8, 9, 17, 26, tzinfo=BJ).timestamp() * 1000)

    report = {"std_picks": {}, "live_like_picks": {}, "replay": [], "summary": {}}
    total_bt = 0.0
    for sess_name, fills, end_ts in (
        ("h00", LIVE["h00"], h00_end),
        ("h00_add", LIVE["h00_add"], h00_end),
        ("h01", LIVE["h01"], h01_end),
    ):
        for f in fills:
            inst = f["inst"]
            entry = float(f["px"])
            sz = float(f["sz"])
            sl_px = float(f["sl"])
            # entry approx ts
            if sess_name == "h01":
                entry_ts = int(datetime(2026, 8, 9, 1, 0, tzinfo=BJ).timestamp() * 1000)
            else:
                entry_ts = int(datetime(2026, 8, 9, 0, 16, tzinfo=BJ).timestamp() * 1000)
            hi, lo, last_c = path_from_entry(inst, entry_ts, end_ts)
            # ESP closed early by exchange SL ~17:25; use path up to that hour
            if inst == "ESP-USDT-SWAP":
                hi2, lo2, _ = path_from_entry(inst, entry_ts, esp_sl_ts)
                if hi2 is not None:
                    hi, lo = hi2, lo2
            hit_sl = hi is not None and hi >= sl_px - 1e-12
            if hit_sl:
                exit_px = LIVE["esp_close"]["px"] if inst == "ESP-USDT-SWAP" else sl_px
                reason = "sl"
            elif inst == "ESP-USDT-SWAP":
                # 1H path never reached SL but live did → candle gap / under-sampled
                exit_px = LIVE["esp_close"]["px"]
                reason = "live_sl_fill_gap"
            else:
                exit_px = last_c or entry
                reason = "eod"
            pnl = short_pnl(entry, exit_px, sz, ctv[inst])
            total_bt += pnl
            row = {
                "session": sess_name,
                "inst": inst,
                "sz": sz,
                "entry": entry,
                "sl": sl_px,
                "path_hi": hi,
                "path_lo": lo,
                "exit": exit_px,
                "reason": reason,
                "ctVal": ctv[inst],
                "pnl": round(pnl, 4),
                "ret_pct": round((entry - exit_px) / entry * 100, 3),
            }
            report["replay"].append(row)
            print(
                f"{sess_name:8s} {inst:16s} sz={sz:4g} entry={entry:.5f} hi={hi} "
                f"exit={exit_px:.5f} ({reason}) pnl={pnl:+.2f}U ret={(entry-exit_px)/entry*100:+.2f}%",
                flush=True,
            )

    # Standard BT pnl if only ALLO (equal margin eq520)
    print("\n=== D) Pure standard BT day PnL (only gated legs, eq=520) ===", flush=True)
    eq = 520.0
    day_pnl = 0.0
    for h, legs in std_picks.items():
        if not legs:
            continue
        budget = eq * 0.95 / 2
        margin = budget / len(legs)
        for x in legs:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", 0.10)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * 5
            pnl = notional * ret - notional * 0.0005 * 2
            day_pnl += pnl
            print(f"  H{h:02d} {x['inst']} ret={ret*100:+.2f}% ({reason}) pnl={pnl:+.2f}")
    print(f"  std BT day total≈ {day_pnl:+.2f}U", flush=True)

    # live known
    live_esp = -86.55
    print("\n=== E) Consistency verdict ===", flush=True)
    esp_replay = sum(r["pnl"] for r in report["replay"] if r["inst"] == "ESP-USDT-SWAP")
    print(f"Live ESP realized: {live_esp:.2f}U", flush=True)
    print(f"Replay ESP (fills×refreshed path/SL): {esp_replay:.2f}U", flush=True)
    print(f"Replay ALL fills total: {total_bt:.2f}U (H/ALLO eod mark on next-hour open approx)", flush=True)
    print(f"Standard gated BT day: {day_pnl:.2f}U", flush=True)
    pick_match = (
        set(x["inst"] for x in std_picks.get(0, [])) == {"H-USDT-SWAP", "ALLO-USDT-SWAP", "ESP-USDT-SWAP"}
        and set(x["inst"] for x in std_picks.get(1, [])) == {"H-USDT-SWAP", "ALLO-USDT-SWAP", "ESP-USDT-SWAP"}
    )
    print(f"Standard pick == live H/ALLO/ESP both hours? {pick_match}", flush=True)
    print(
        f"Live-like (vol>=5M) H00 has H? "
        f"{any(x['inst']=='H-USDT-SWAP' for x in live_like.get(0,[]))} "
        f"ESP? {any(x['inst']=='ESP-USDT-SWAP' for x in live_like.get(0,[]))}",
        flush=True,
    )

    report["summary"] = {
        "live_esp_realized": live_esp,
        "replay_esp_pnl": round(esp_replay, 2),
        "replay_all_pnl": round(total_bt, 2),
        "std_bt_day_pnl": round(day_pnl, 2),
        "std_pick_matches_live": pick_match,
        "esp_pnl_close": abs(esp_replay - live_esp) < 15,
        "note": "H/ALLO topup sizes approximated from net inventory; ESP from sl_commons",
    }
    for h, legs in std_picks.items():
        report["std_picks"][str(h)] = [
            {"inst": x["inst"], "rank_ret": x["rank_ret"], "vol": x["vol"]} for x in legs
        ]
    for h, legs in live_like.items():
        report["live_like_picks"][str(h)] = legs
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
