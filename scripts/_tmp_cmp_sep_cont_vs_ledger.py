# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
CONT = FLOW / "F_probe_bj01_sm08L_cont_oct25_sep26_daily.csv"
SEP = FLOW / "F_overnight_A_bj01_sm_nof30_sep26_daily.csv"


def load(p: Path) -> list[dict]:
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    cr = load(CONT)
    sr = load(SEP)

    print("=== CONT Aug25–Sep30 ===")
    for r in cr:
        d = r["日期"]
        if d < "2026-08-25" or d > "2026-09-30":
            continue
        print(
            f"{d} eq={float(r['已实现权益']):.1f} "
            f"pnl={float(r['当日盈亏']):+.1f} "
            f"ret={float(r['当日收益率%']):+.2f}% "
            f"ent={r.get('当日开仓')} trail={r.get('当日移动止损')} "
            f"sl={r.get('当日止损')}"
        )

    print()
    print("=== LEDGER SEP seed500 ===")
    for r in sr:
        print(
            f"{r['日期']} eq={float(r['已实现权益']):.1f} "
            f"pnl={float(r['当日盈亏']):+.1f} "
            f"ret={float(r['当日收益率%']):+.2f}% "
            f"ent={r.get('当日开仓')} trail={r.get('当日移动止损')} "
            f"sl={r.get('当日止损')}"
        )

    csep = [r for r in cr if str(r["日期"]).startswith("2026-09")]
    print()
    print(
        f"cont Sep: start_eq_from_Aug31={next(r for r in cr if r['日期']=='2026-08-31')['已实现权益']} "
        f"→ Sep30={csep[-1]['已实现权益']} "
        f"sum_pnl={sum(float(r['当日盈亏']) for r in csep):.1f}"
    )
    print(
        f"ledger Sep: day1={sr[0]['已实现权益']} → end={sr[-1]['已实现权益']} "
        f"sum_pnl={sum(float(r['当日盈亏']) for r in sr):.1f}"
    )

    # Day-by-day sign compare where both exist
    sm = {r["日期"]: r for r in sr}
    print()
    print("=== day pnl sign: cont vs ledger ===")
    both_pos = both_neg = c_pos_l_neg = c_neg_l_pos = 0
    for r in csep:
        d = r["日期"]
        if d not in sm:
            continue
        cp = float(r["当日盈亏"])
        lp = float(sm[d]["当日盈亏"])
        if cp >= 0 and lp >= 0:
            both_pos += 1
            tag = "++"
        elif cp < 0 and lp < 0:
            both_neg += 1
            tag = "--"
        elif cp >= 0 and lp < 0:
            c_pos_l_neg += 1
            tag = "+-"
        else:
            c_neg_l_pos += 1
            tag = "-+"
        if tag in ("+-", "-+") or abs(cp) > 200 or abs(lp) > 50:
            print(
                f"{d} cont={cp:+.1f} ledger={lp:+.1f} {tag} "
                f"ent {r.get('当日开仓')}/{sm[d].get('当日开仓')}"
            )
    print(
        f"sign counts ++={both_pos} --={both_neg} "
        f"cont+/led-={c_pos_l_neg} cont-/led+={c_neg_l_pos}"
    )


if __name__ == "__main__":
    main()
