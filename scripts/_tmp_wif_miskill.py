# -*- coding: utf-8 -*-
"""Compare process wif_exit kills vs act10 baseline same entries."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"


def bj(ms) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=BJ).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def trades(x):
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for k in ("trades", "rows", "items"):
            if k in x:
                return x[k]
    return []


def entry_ms(t) -> int:
    et = t.get("entry_ts") or t.get("t_entry") or t.get("opened_ts")
    if et is None:
        return 0
    et = float(et)
    if et < 1e12:
        et *= 1000
    return int(et) // 60_000 * 60_000


def exit_ms(t) -> int:
    et = t.get("exit_ts") or t.get("t_exit")
    if et is None:
        return 0
    et = float(et)
    if et < 1e12:
        et *= 1000
    return int(et)


def main() -> None:
    base = trades(
        json.loads(
            (FLOW / "F_trades_A_bj01_sm_slv06_act10p70_jan25.json").read_text(
                encoding="utf-8"
            )
        )
    )
    wif = trades(
        json.loads(
            (FLOW / "F_trades_A_bj01_sm_slv06_wif_jan25.json").read_text(
                encoding="utf-8"
            )
        )
    )
    print(f"base={len(base)} wif={len(wif)} keys={list(base[0].keys())[:25]}")

    bix: dict[tuple[str, int], list] = {}
    for t in base:
        inst = str(t.get("inst") or t.get("inst_id") or "")
        bix.setdefault((inst, entry_ms(t)), []).append(t)

    wif_ex = [t for t in wif if str(t.get("reason") or "") == "wif_exit"]
    print(f"wif_exit n={len(wif_ex)}")
    print()
    hdr = (
        f"{'inst':22} {'entry':19} {'wif_t':8} {'wif_pnl':8} | "
        f"{'base_reason':14} {'base_t':8} {'base_pnl':8}  verdict"
    )
    print(hdr)

    kill_win = []
    early_cut_better_base = []  # wif worse than base (base less negative or green)
    saved = []
    no_match = []

    for t in sorted(wif_ex, key=entry_ms):
        inst = str(t.get("inst") or t.get("inst_id") or "")
        em = entry_ms(t)
        w_pnl = float(t.get("pnl") or 0)
        w_ex = bj(exit_ms(t))[-8:]
        cands = bix.get((inst, em), [])
        if not cands:
            print(
                f"{inst:22} {bj(em):19} {w_ex:8} {w_pnl:8.1f} | "
                f"{'NO_MATCH':14}"
            )
            no_match.append(t)
            continue
        b = cands[0]
        b_pnl = float(b.get("pnl") or 0)
        b_r = str(b.get("reason") or "")
        b_ex = bj(exit_ms(b))[-8:]
        if b_pnl > 1e-9:
            v = "MISKILL"
            kill_win.append((t, b))
        elif w_pnl + 1 < b_pnl:
            # wif more negative than base (base was better / less loss)
            v = "cut_worse"
            early_cut_better_base.append((t, b))
        elif b_pnl + 1 < w_pnl:
            v = "saved"
            saved.append((t, b))
        else:
            v = "similar"
        print(
            f"{inst:22} {bj(em):19} {w_ex:8} {w_pnl:8.1f} | "
            f"{b_r:14} {b_ex:8} {b_pnl:8.1f}  {v}"
        )

    print()
    print(
        f"MISKILL (base green)={len(kill_win)} "
        f"sum_base_pnl={sum(float(b.get('pnl') or 0) for _, b in kill_win):.1f}"
    )
    for t, b in kill_win:
        print(
            f"  {t.get('inst')} entry={bj(entry_ms(t))} "
            f"wif={float(t.get('pnl') or 0):.1f} -> base {b.get('reason')} "
            f"{float(b.get('pnl') or 0):.1f} exit={bj(exit_ms(b))}"
        )
    print(
        f"cut_worse (base less loss)={len(early_cut_better_base)} "
        f"delta_sum={sum(float(t.get('pnl') or 0) - float(b.get('pnl') or 0) for t, b in early_cut_better_base):.1f}"
    )
    for t, b in early_cut_better_base:
        print(
            f"  {t.get('inst')} wif={float(t.get('pnl') or 0):.1f} "
            f"base={b.get('reason')} {float(b.get('pnl') or 0):.1f}"
        )
    print(
        f"saved (base worse)={len(saved)} "
        f"delta_sum={sum(float(t.get('pnl') or 0) - float(b.get('pnl') or 0) for t, b in saved):.1f}"
    )
    for t, b in saved:
        print(
            f"  {t.get('inst')} wif={float(t.get('pnl') or 0):.1f} "
            f"base={b.get('reason')} {float(b.get('pnl') or 0):.1f}"
        )
    print(f"no_match={len(no_match)}")


if __name__ == "__main__":
    main()
