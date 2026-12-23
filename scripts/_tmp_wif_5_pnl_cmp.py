# -*- coding: utf-8 -*-
"""PnL: wif fire vs baseline exit for the 5 seed-rule hits."""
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
HOUR = 3_600_000
MIN = 60_000
SLIP = 0.0015
FLOW = ROOT / "runs" / "bt_flows"


def main() -> None:
    hits = json.loads(
        (FLOW / "F_probe_bj01_wif_exit_act10path_screen.json").read_text(
            encoding="utf-8"
        )
    )["all_hits"]
    keep_ms = ovn._ms(ovn._win("jan25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - HOUR
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4
    )
    ib.drop_cache_daily = False

    sum_base = sum_wif = 0.0
    for h in hits:
        lab, inst = h["lab"], h["inst"]
        trades = json.loads(
            (FLOW / f"F_trades_A_bj01_sm_slv06_act10p70_{lab}.json").read_text(
                encoding="utf-8"
            )
        )
        t = next(
            x
            for x in trades
            if x.get("inst") == inst and x.get("entry_bj") == h["entry_bj"]
        )
        entry = float(t["entry_px"])
        margin = float(t.get("margin") or 0)
        base_pnl = float(t.get("pnl") or 0)
        base_ret = float(t.get("px_ret") or 0)
        fire_end = datetime.strptime(h["wif_fire_bj"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=BJ
        )
        fire_ms = (int(fire_end.timestamp() * 1000) // MIN) * MIN
        href = (fire_ms // HOUR) * HOUR
        by = {}
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                pass
        if fire_ms not in by:
            raise KeyError(f"no 1m {inst} @{h['wif_fire_bj']} ts={fire_ms}")
        c = by[fire_ms][3]
        rc = c / entry - 1.0
        wif_ret = (1.0 + rc) * (1.0 - SLIP) - 1.0
        notional = margin * 5.0
        fee_drag = (base_pnl - notional * base_ret) if notional else 0.0
        wif_pnl = notional * wif_ret + fee_drag
        delta = wif_pnl - base_pnl
        sum_base += base_pnl
        sum_wif += wif_pnl
        print(
            f"{lab:6} {inst:18} hold={h['hold_m_at_fire']:4d}m",
            flush=True,
        )
        print(
            f"  不拦: {h['base_reason']:16} pnl={base_pnl:+8.2f}  "
            f"exit={h['base_exit_bj']}",
            flush=True,
        )
        print(
            f"  拦住: wif_exit         pnl={wif_pnl:+8.2f}  "
            f"fire={h['wif_fire_bj']} rc={rc*100:.2f}%",
            flush=True,
        )
        print(f"  差值: {delta:+8.2f}", flush=True)

    print("---", flush=True)
    print(
        f"5笔合计 不拦={sum_base:+.2f}  拦住={sum_wif:+.2f}  "
        f"差值={sum_wif - sum_base:+.2f}",
        flush=True,
    )


if __name__ == "__main__":
    main()
