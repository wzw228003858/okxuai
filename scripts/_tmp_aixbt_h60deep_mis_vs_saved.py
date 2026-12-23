# -*- coding: utf-8 -*-
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR, MIN = 3_600_000, 60_000
FLOW = ROOT / "runs" / "bt_flows"
hits = json.loads(
    (FLOW / "F_probe_bj01_aixbt_h60deep_screen.json").read_text(encoding="utf-8")
)["by_variant"]["h60deep"]["rows"]
screen = {
    (h["lab"], h["sym"]): h
    for h in json.loads(
        (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(encoding="utf-8")
    )["all_hits"]
}


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


ib = IntraBarResolver(offline=False)
ib.drop_cache_daily = False

for r in hits:
    h = screen[(r["lab"], r["sym"])]
    em = bj_ms(h["entry_bj"])
    by = {}
    href = (em // HOUR) * HOUR
    while href <= em + 6 * HOUR:
        for row in ib._hour_rows(h["inst"], "1m", href, fetch=True) or []:
            ts = int(float(row[0]))
            by[ts] = tuple(float(x) for x in row[1:5])
        href += HOUR
    t0 = (em // MIN) * MIN
    entry = by[t0][0]
    fire_hold = int(r["fire_hold_m"])
    fire_bar = t0 + (fire_hold - 1) * MIN
    peak = 0.0
    max60 = 0.0
    ease = None
    local3 = None
    first3 = None
    min_after60 = None
    for i in range(fire_hold):
        t = t0 + i * MIN
        g = by.get(t)
        if not g:
            continue
        _o, hi, lo, c = g
        hold = i + 1
        fav = (entry - lo) / entry
        adv = (c - entry) / entry
        peak = max(peak, fav)
        if hold <= 60:
            max60 = max(max60, adv)
        if first3 is None and adv >= 0.03:
            first3 = hold
            local3 = adv
        if first3 is not None:
            if adv > local3:
                local3 = adv
            if local3 - adv >= 0.02 and ease is None:
                ease = hold
        if hold >= 60:
            min_after60 = adv if min_after60 is None else min(min_after60, adv)
    g = by[fire_bar]
    adv_c = (g[3] - entry) / entry
    adv_h = (g[1] - entry) / entry
    dip = None if min_after60 is None else max60 - min_after60
    print(
        f"{r['tag']:7} {r['lab']} {r['sym']:8} fire={fire_hold} "
        f"h60={max60*100:.1f}% dip={None if dip is None else round(dip*100,1)} "
        f"ease={ease} fire_c={adv_c*100:.1f}% fire_h={adv_h*100:.1f}% "
        f"wick={(adv_h-adv_c)*100:.1f} nb={r['noblock_reason']} d={r['delta']:+.1f}"
    )
