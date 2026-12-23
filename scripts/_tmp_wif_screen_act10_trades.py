# -*- coding: utf-8 -*-
"""Screen seed-aligned wif_exit on existing act10p70 keep_trades.

Rule: mae60>=3%; after first MAE>=3% grind>=600m; peak<0.5%; MAE>=6%;
still red; never reclaim. Window jan25–sep26. 1m via IntraBar hour chunks.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_wif_exit_act10path_screen.json"
MONTHS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
    "oct25",
    "nov25",
    "dec25",
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
HOUR = 3_600_000
MIN = 60_000


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def _bars_until(ib: IntraBarResolver, inst: str, em: int, exit_ms: int) -> dict[int, tuple]:
    """1m bars from entry_minute through baseline exit hour (inclusive)."""
    t0 = (em // HOUR) * HOUR
    t1 = (int(exit_ms) // HOUR) * HOUR
    by: dict[int, tuple] = {}
    href = t0
    while href <= t1:
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def first_wif_fire(
    by: dict[int, tuple], entry_px: float, em: int, exit_ms: int
) -> tuple[int | None, float, float, float]:
    peak = mae = mae60 = 0.0
    mae3_ts: int | None = None
    reclaim = False
    end60 = em + 60 * MIN
    tt = em
    end = int(exit_ms)
    last_rc = 0.0
    while tt <= end:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h, l, c = got[1], got[2], got[3]
            fav = h / entry_px - 1.0
            adv = (entry_px - l) / entry_px
            rc = c / entry_px - 1.0
            last_rc = rc
            peak = max(peak, fav)
            mae = max(mae, adv)
            if tt < end60:
                mae60 = max(mae60, adv)
            if mae3_ts is None and mae >= 0.03 - 1e-15:
                mae3_ts = int(tt)
            if c >= entry_px - 1e-15:
                reclaim = True
            if peak >= 0.005 - 1e-15 or reclaim:
                return None, peak, mae, last_rc
            grind_ok = (
                mae3_ts is not None and (tt - mae3_ts) // MIN + 1 >= 600
            )
            if (
                grind_ok
                and peak < 0.005 - 1e-15
                and mae >= 0.06 - 1e-15
                and mae60 >= 0.03 - 1e-15
                and rc < 0
                and not reclaim
            ):
                return tt, peak, mae, rc
        tt += MIN
    return None, peak, mae, last_rc


def main() -> None:
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=keep_ms,
        keep_to_ms=last_ms + HOUR,
        http_workers=4,
    )
    ib.drop_cache_daily = False
    by_lab: dict[str, dict] = {}
    hits: list[dict] = []
    n_long = 0
    n_hit = 0
    n_miskill = 0
    n_saved = 0
    n_similar = 0

    for lab in MONTHS:
        p = FLOW / f"F_trades_A_bj01_sm_slv06_act10p70_{lab}.json"
        if not p.exists():
            by_lab[lab] = {"error": "missing trades"}
            print(f"{lab}: MISSING", flush=True)
            continue
        rows = json.loads(p.read_text(encoding="utf-8"))
        lab_hit = lab_mis = lab_saved = 0
        for t in rows:
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            et = float(t["entry_ts"])
            xt = float(t["exit_ts"])
            if et < 1e12:
                et *= 1000.0
                xt *= 1000.0
            em = int(et) // MIN * MIN
            by = _bars_until(ib, str(t["inst"]), em, int(xt))
            fire_t, peak, mae, rc = first_wif_fire(
                by, float(t["entry_px"]), em, int(xt)
            )
            if fire_t is None:
                continue
            if fire_t + 59_999 >= int(xt):
                continue
            n_hit += 1
            lab_hit += 1
            base_pnl = float(t.get("pnl") or 0)
            base_r = str(t.get("reason") or "")
            if base_pnl > 1e-9:
                tag = "MISKILL"
                n_miskill += 1
                lab_mis += 1
            elif base_pnl < -1e-9:
                tag = "saved_base_loss"
                n_saved += 1
                lab_saved += 1
            else:
                tag = "similar"
                n_similar += 1
            hits.append(
                {
                    "lab": lab,
                    "inst": t.get("inst"),
                    "tag": tag,
                    "entry_bj": t.get("entry_bj"),
                    "base_exit_bj": t.get("exit_bj"),
                    "wif_fire_bj": bj(fire_t + 59_999),
                    "hold_m_at_fire": (fire_t - em) // MIN + 1,
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                    "rc_pct": round(rc * 100, 3),
                    "base_reason": base_r,
                    "base_pnl": round(base_pnl, 2),
                }
            )

        by_lab[lab] = {
            "n_long": sum(1 for t in rows if str(t.get("side") or "") == "long"),
            "n_wif": lab_hit,
            "n_miskill": lab_mis,
            "n_saved_base_loss": lab_saved,
        }
        print(
            f"{lab}: long={by_lab[lab]['n_long']} wif={lab_hit} "
            f"miskill={lab_mis} saved_loss={lab_saved}",
            flush=True,
        )

    miskills = [h for h in hits if h["tag"] == "MISKILL"]
    payload = {
        "note": (
            "2026-10-21 seed two-phase offline on act10p70 F_trades jan25–sep26. "
            "1m via IntraBar hour chunks. "
            "wif=mae60>=3%+after first mae3 grind>=600m+peak<0.5%+MAE>=6%+red+no reclaim. "
            "MISKILL=fire before baseline exit and base pnl>0."
        ),
        "n_long": n_long,
        "n_wif_fire": n_hit,
        "n_miskill": n_miskill,
        "n_saved_base_loss": n_saved,
        "n_similar": n_similar,
        "by_lab": by_lab,
        "miskills": miskills,
        "all_hits": hits,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"TOTAL long={n_long} wif_fire={n_hit} miskill={n_miskill} "
        f"saved_base_loss={n_saved}",
        flush=True,
    )
    for h in miskills:
        print(
            f"  MISKILL {h['lab']} {h['inst']} "
            f"{h['entry_bj']}->{h['wif_fire_bj']} "
            f"base={h['base_reason']} {h['base_pnl']:+.1f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
