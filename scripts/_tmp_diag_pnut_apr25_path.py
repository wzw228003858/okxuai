# -*- coding: utf-8 -*-
"""apr25: 基线 aave keep_trades vs pnut 全窗路径差。"""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path("runs/bt_flows")
BASE = "A_bj01_sm_slv06_aave"
PNUT = "A_bj01_sm_slv06_pnut"
LAB = "apr25"


def load(tag: str) -> list[dict]:
    return json.loads((FLOW / f"F_trades_{tag}_{LAB}.json").read_text(encoding="utf-8"))


def key(t: dict) -> tuple:
    return (
        str(t.get("inst") or ""),
        str(t.get("side") or ""),
        str(t.get("entry_bj") or "")[:16],
    )


def main() -> None:
    b = load(BASE)
    p = load(PNUT)
    kb = {key(t): t for t in b}
    kp = {key(t): t for t in p}
    only_b = [kb[k] for k in kb if k not in kp]
    only_p = [kp[k] for k in kp if k not in kb]
    both = [k for k in kb if k in kp]

    print(f"base n={len(b)} pnut n={len(p)}")
    print(f"same entry keys={len(both)} only_base={len(only_b)} only_pnut={len(only_p)}")
    print(f"base pnl sum={sum(float(t.get('pnl') or 0) for t in b):.1f}")
    print(f"pnut pnl sum={sum(float(t.get('pnl') or 0) for t in p):.1f}")

    # AVAX seed-like
    for tag, rows in (("base", b), ("pnut", p)):
        for t in rows:
            if "AVAX" in str(t.get("inst")) and str(t.get("entry_bj", "")).startswith(
                "2025-04-13"
            ):
                print(
                    f"  AVAX {tag}: reason={t.get('reason')} pnl={float(t.get('pnl') or 0):+.2f} "
                    f"exit={t.get('exit_bj')} entry={t.get('entry_bj')}"
                )

    # reason/pnl change on shared entries
    chg = []
    for k in both:
        tb, tp = kb[k], kp[k]
        rb, rp = str(tb.get("reason")), str(tp.get("reason"))
        pb, pp = float(tb.get("pnl") or 0), float(tp.get("pnl") or 0)
        if rb != rp or abs(pb - pp) > 0.05:
            chg.append((k, rb, rp, pb, pp, pp - pb))
    chg.sort(key=lambda x: x[5])
    print(f"\nshared legs with reason/pnl change: {len(chg)}")
    print("worst Δ (pnut-base):")
    for row in chg[:12]:
        k, rb, rp, pb, pp, d = row
        print(
            f"  {k[0].split('-')[0]:8} {k[2]} {rb}->{rp} "
            f"{pb:+.1f}->{pp:+.1f} Δ={d:+.1f}"
        )
    print("best Δ:")
    for row in chg[-8:]:
        k, rb, rp, pb, pp, d = row
        print(
            f"  {k[0].split('-')[0]:8} {k[2]} {rb}->{rp} "
            f"{pb:+.1f}->{pp:+.1f} Δ={d:+.1f}"
        )

    print("\nonly_base (lost under pnut path) top by |pnl|:")
    only_b.sort(key=lambda t: abs(float(t.get("pnl") or 0)), reverse=True)
    for t in only_b[:10]:
        print(
            f"  {str(t.get('inst')).split('-')[0]:8} {t.get('entry_bj')} "
            f"{t.get('reason')} {float(t.get('pnl') or 0):+.1f}"
        )
    print("only_pnut (new under pnut path) top by |pnl|:")
    only_p.sort(key=lambda t: abs(float(t.get("pnl") or 0)), reverse=True)
    for t in only_p[:10]:
        print(
            f"  {str(t.get('inst')).split('-')[0]:8} {t.get('entry_bj')} "
            f"{t.get('reason')} {float(t.get('pnl') or 0):+.1f}"
        )

    # paper screen hit for AVAX
    scr = json.loads(
        (FLOW / "F_probe_bj01_pnut_exit_screen_v2.json").read_text(encoding="utf-8")
    )
    for h in scr["hits"]:
        if h["lab"] == "apr25" and "AVAX" in h["inst"]:
            print(
                f"\npaper screen AVAX: tag={h['tag']} block={h['block_pnl']} "
                f"noblock={h['noblock_pnl']} Δ={h['delta']} base={h['base_reason']}"
            )


if __name__ == "__main__":
    main()
