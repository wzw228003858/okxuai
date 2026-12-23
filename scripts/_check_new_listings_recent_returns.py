#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OKX newly listed USDT-SWAP: market returns over recent days."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
UNI = ROOT / "runs" / "universe_all_usdt_swap.json"
OUT = ROOT / "runs" / "bt_flows" / "new_listings_recent_returns.json"

# Listed within this many days = "新上"
LISTED_WITHIN_DAYS = 30
# Return windows
RET_WINDOWS = (3, 7, 14)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _ret_from_candles(rows: list, t0: int, t1: int) -> dict | None:
    """Close-to-close between first bar >=t0 and last bar <=t1."""
    if not rows:
        return None
    # rows: [ts, o, h, l, c, vol, ...]
    in_win = [r for r in rows if t0 <= int(r[0]) <= t1]
    if len(in_win) < 2:
        # fallback: any bars overlapping
        in_win = [r for r in rows if int(r[0]) <= t1]
        if len(in_win) < 2:
            return None
        in_win = [r for r in in_win if int(r[0]) >= t0] or in_win[-48:]
    if len(in_win) < 2:
        return None
    o = float(in_win[0][1] or 0)
    c = float(in_win[-1][4] or 0)
    hi = max(float(r[2] or 0) for r in in_win)
    lo = min(float(r[3] or 1e99) for r in in_win if float(r[3] or 0) > 0)
    if o <= 0 or c <= 0:
        return None
    return {
        "ret_pct": round((c / o - 1.0) * 100, 3),
        "open": o,
        "close": c,
        "high": hi,
        "low": lo,
        "max_up_pct": round((hi / o - 1.0) * 100, 3) if o else None,
        "max_dn_pct": round((lo / o - 1.0) * 100, 3) if o else None,
        "bars": len(in_win),
        "from": datetime.fromtimestamp(int(in_win[0][0]) / 1000, BJ).strftime(
            "%Y-%m-%d %H:%M"
        ),
        "to": datetime.fromtimestamp(int(in_win[-1][0]) / 1000, BJ).strftime(
            "%Y-%m-%d %H:%M"
        ),
    }


def main() -> int:
    now = datetime.now(BJ)
    now_ms = _ms(now)
    listed_after = now - timedelta(days=LISTED_WITHIN_DAYS)
    listed_after_ms = _ms(listed_after)

    raw = json.loads(UNI.read_text(encoding="utf-8"))
    items = raw.get("instruments") or []
    news = []
    for it in items:
        inst = str(it.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        lt = int(it.get("listTime") or 0)
        if lt <= 0 or lt < listed_after_ms:
            continue
        news.append((inst, lt))
    news.sort(key=lambda x: x[1], reverse=True)

    print(
        f"asof={now:%Y-%m-%d %H:%M} listed_within={LISTED_WITHIN_DAYS}d n={len(news)}",
        flush=True,
    )

    rows_out = []
    for inst, lt in news:
        base = inst.split("-")[0]
        listed_dt = datetime.fromtimestamp(lt / 1000, BJ)
        age_d = (now_ms - lt) / 86400000.0
        candles = load_stored_candles(inst, "1H")
        rets = {}
        for d in RET_WINDOWS:
            t0 = _ms(now - timedelta(days=d))
            # don't start before listing
            t0 = max(t0, lt)
            rets[f"{d}d"] = _ret_from_candles(candles, t0, now_ms)
        # since list
        since = _ret_from_candles(candles, lt, now_ms)
        row = {
            "base": base,
            "inst": inst,
            "listTime": lt,
            "listed_bj": listed_dt.strftime("%Y-%m-%d %H:%M"),
            "age_days": round(age_d, 2),
            "bars_1h": len(candles),
            "since_list": since,
            "rets": rets,
        }
        rows_out.append(row)
        s3 = (rets.get("3d") or {}).get("ret_pct")
        s7 = (rets.get("7d") or {}).get("ret_pct")
        sl = (since or {}).get("ret_pct")
        print(
            f"  {base:12s} listed={listed_dt:%m-%d %H:%M} age={age_d:5.1f}d "
            f"3d={s3 if s3 is not None else '—':>8} "
            f"7d={s7 if s7 is not None else '—':>8} "
            f"since={sl if sl is not None else '—':>8} "
            f"bars={len(candles)}",
            flush=True,
        )

    # summary
    def _avg(key_path: str) -> float | None:
        vals = []
        for r in rows_out:
            if key_path == "since":
                v = (r.get("since_list") or {}).get("ret_pct")
            else:
                v = ((r.get("rets") or {}).get(key_path) or {}).get("ret_pct")
            if v is not None:
                vals.append(float(v))
        if not vals:
            return None
        return round(sum(vals) / len(vals), 3)

    report = {
        "asof": now.strftime("%Y-%m-%d %H:%M"),
        "listed_within_days": LISTED_WITHIN_DAYS,
        "n": len(rows_out),
        "avg_ret_3d": _avg("3d"),
        "avg_ret_7d": _avg("7d"),
        "avg_ret_since_list": _avg("since"),
        "coins": rows_out,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\navg 3d={report['avg_ret_3d']} 7d={report['avg_ret_7d']} "
        f"since_list={report['avg_ret_since_list']}",
        flush=True,
    )
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
