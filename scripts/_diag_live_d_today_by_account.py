#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Per-account BJ-today D live open/close summary from live_board_D.log."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "runs" / "live_board_D.log"
BJ = timezone(timedelta(hours=8))
DAY = datetime.now(tz=BJ).strftime("%Y-%m-%d")
ACCOUNTS = ["D_czd", "D_dl", "D_ry", "D_wl", "D_wzwzh"]


def main() -> int:
    if not LOG.is_file():
        print(f"missing {LOG}")
        return 1

    # Correlate size-plan / LONG-SHORT lines to accounts by interleaving order
    # (shared entry fires 5 accounts nearly together). Also parse tick lines.
    size_plans: list[dict] = []
    opens: list[dict] = []  # ts, side, inst, sz, entry, cid
    closes: list[dict] = []  # ts, inst, reason
    ticks: dict[str, list] = defaultdict(list)  # acc -> (ts, action, open, eq)
    trail_exits: list[str] = []
    skip_h1: list[str] = []

    size_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] size plan session=(?P<sess>{DAY}_h\d+) "
        r".*eq=(?P<eq>[0-9.]+) sleeve=(?P<sleeve>[0-9.]+) free=(?P<free>[0-9.]+) "
        r"locked=(?P<locked>[0-9.]+) avail=(?P<avail>[0-9.]+) slots=(?P<slots>\d+)/\d+ "
        r".*n_plan=(?P<n_plan>\d+) pending=(?P<pending>\d+) held=(?P<held>\[[^\]]*\]) "
        r"margins=(?P<margins>\{.*\}|[-0-9.]+)"
    )
    open_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] (?P<side>LONG|SHORT) (?P<inst>\S+) "
        r"sz=(?P<sz>[0-9.]+) entry=(?P<entry>[0-9.eE+-]+) .*cid=(?P<cid>\S+)"
    )
    close_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] close resolve (?P<inst>\S+) -> (?P<reason>.+)"
    )
    tick_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] tick book=D account=(?P<acc>D_\w+) "
        r"action=(?P<action>\S+) open=(?P<open>\d+) eq=(?P<eq>[0-9.]+)"
    )
    trail_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] trail through floor .* (?P<side>long|short) "
        r"(?P<inst>\S+) last=(?P<last>[0-9.]+) floor=(?P<floor>[0-9.]+) peak=(?P<peak>[0-9.]+)"
    )
    skip_re = re.compile(
        rf"^{DAY} (?P<ts>[0-9:,]+) \[INFO\] bj01 long flat before 01:00 → skip H1 day={DAY} reason=(?P<reason>\S+)"
    )

    with LOG.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not line.startswith(DAY):
                continue
            m = size_re.match(line.rstrip())
            if m:
                size_plans.append(m.groupdict())
                continue
            m = open_re.match(line.rstrip())
            if m:
                opens.append(m.groupdict())
                continue
            m = close_re.match(line.rstrip())
            if m:
                closes.append(m.groupdict())
                continue
            m = tick_re.match(line.rstrip())
            if m:
                d = m.groupdict()
                ticks[d["acc"]].append(d)
                continue
            m = trail_re.match(line.rstrip())
            if m:
                trail_exits.append(line.rstrip()[:220])
                continue
            m = skip_re.match(line.rstrip())
            if m:
                skip_h1.append(line.rstrip()[:220])

    # Map opens to accounts via cid suffix patterns are shared; better:
    # After each size-plan batch for a session, next N LONG/SHORT belong to those
    # accounts in the same order as size plans for that session micro-window.
    # Heuristic: group by second timestamp window (same second).

    def bucket(ts: str) -> str:
        # HH:MM:SS
        return ts[:8]

    # Build session open attribution: for each second with size plans, order accounts
    # by matching subsequent entered ticks' eq to size plan eq.
    by_acc_opens: dict[str, list] = defaultdict(list)
    by_acc_closes: dict[str, list] = defaultdict(list)

    # Match open cid hour to account via fill order + eq proximity to size plan
    # Collect size plans with inferred account from nearest entered tick eq
    plans_acc: list[tuple[dict, str | None]] = []
    for sp in size_plans:
        eq = float(sp["eq"])
        best = None
        best_d = 1e18
        # look ticks within same second or +30s with action entered/hold
        for acc, rows in ticks.items():
            for t in rows:
                if t["ts"][:8] < sp["ts"][:8]:
                    continue
                if t["ts"][:8] > sp["ts"][:8] and t["ts"] > sp["ts"][:12] + "60":
                    break
                # compare within 2 minutes
                if abs(float(t["eq"]) - eq) < best_d:
                    best_d = abs(float(t["eq"]) - eq)
                    best = acc
                if best_d < 0.05:
                    break
            if best_d < 0.05:
                break
        plans_acc.append((sp, best if best_d < 1.0 else None))

    # Attribute opens: for each open, find size plan same session whose margins contain inst
    # and whose timestamp is just before open; prefer unmatched plans
    used_plan = set()
    for op in opens:
        sess = None
        m = re.search(rf"{DAY.replace('-','')}h(\d{{2}})", op["cid"])
        # cid like bc20261028h00LSOXL...
        m2 = re.search(r"h(\d{2})", op["cid"])
        hour = m2.group(1) if m2 else "?"
        sess = f"{DAY}_h{hour.lstrip('0') or '0'}"
        # normalize h00
        sess = f"{DAY}_h{int(hour):02d}" if False else f"{DAY}_h{hour}"
        # plans use h00 / h01
        sess = f"{DAY}_h{hour}"
        cand = []
        for i, (sp, acc) in enumerate(plans_acc):
            if i in used_plan:
                continue
            if sp["sess"] != sess:
                continue
            if op["inst"] not in sp["margins"]:
                continue
            if sp["ts"] > op["ts"]:
                continue
            cand.append((i, sp, acc))
        if not cand:
            by_acc_opens["_unknown"].append(op)
            continue
        # closest plan ts before open
        cand.sort(key=lambda x: x[1]["ts"], reverse=True)
        i, sp, acc = cand[0]
        # don't mark used for multi-leg same plan — same plan covers multiple insts
        # mark (plan_idx, inst)
        key = (i, op["inst"])
        if key in used_plan:
            # next cand
            assigned = False
            for i2, sp2, acc2 in cand[1:]:
                key2 = (i2, op["inst"])
                if key2 in used_plan:
                    continue
                used_plan.add(key2)
                by_acc_opens[acc2 or "_unknown"].append({**op, "margin": _margin(sp2, op["inst"]), "plan_eq": sp2["eq"], "sess": sess})
                assigned = True
                break
            if not assigned:
                by_acc_opens[acc or "_unknown"].append({**op, "margin": _margin(sp, op["inst"]), "plan_eq": sp["eq"], "sess": sess})
        else:
            used_plan.add(key)
            by_acc_opens[acc or "_unknown"].append({**op, "margin": _margin(sp, op["inst"]), "plan_eq": sp["eq"], "sess": sess})

    # Closes: hard to attribute by account from log (no account on close resolve).
    # Use tick open-count drops + eq changes around close times instead.
    # Simpler: print per-account size plans + opens attributed, then equity path.

    print(f"day={DAY}")
    print(f"skip_h1 lines: {len(skip_h1)}")
    for s in skip_h1:
        print(" ", s)

    for acc in ACCOUNTS:
        rows = ticks.get(acc, [])
        if not rows:
            print(f"\n## {acc}: no ticks")
            continue
        first = rows[0]
        last = rows[-1]
        # equity at day start ~ first tick after 00:00
        eq0 = None
        for t in rows:
            if t["ts"].startswith("00:00"):
                eq0 = float(t["eq"])
                break
        if eq0 is None:
            eq0 = float(first["eq"])
        eq1 = float(last["eq"])
        # max open during day
        max_open = max(int(t["open"]) for t in rows)
        # eq around 00:00:30 (after fills) and after h01
        def eq_near(prefix: str) -> float | None:
            for t in rows:
                if t["ts"].startswith(prefix):
                    return float(t["eq"])
            return None

        print(f"\n## {acc}")
        print(f"  eq_start≈{eq0:.2f}  eq_now≈{eq1:.2f}  Δ≈{eq1-eq0:+.2f}  max_open={max_open}  last_action={last['action']}")
        opens_acc = by_acc_opens.get(acc, [])
        if not opens_acc:
            print("  opens: (attribution miss — see size plans below)")
        else:
            print("  opens:")
            for op in opens_acc:
                print(
                    f"    {op['ts']} {op['sess']} {op['side']} {op['inst']} "
                    f"sz={op['sz']} entry={op['entry']} margin≈{op.get('margin','?')} "
                    f"plan_eq={op.get('plan_eq','?')}"
                )

        # size plans attributed to this account
        print("  size plans:")
        for sp, a in plans_acc:
            if a != acc:
                continue
            print(
                f"    {sp['ts']} {sp['sess']} eq={sp['eq']} sleeve={sp['sleeve']} "
                f"free={sp['free']} locked={sp['locked']} pending={sp['pending']} "
                f"held={sp['held']} margins={sp['margins']}"
            )

        # notable ticks: entered, and open count changes
        prev_o = None
        print("  open-count changes:")
        for t in rows:
            o = int(t["open"])
            if prev_o is None or o != prev_o:
                if t["action"] in ("entered", "hold", "enter_fail", "wait_funds", "wait_block_last") or o != prev_o:
                    if prev_o is None or o != prev_o or t["action"] == "entered":
                        print(f"    {t['ts']} action={t['action']} open={o} eq={t['eq']}")
                prev_o = o

    if by_acc_opens.get("_unknown"):
        print("\n## _unknown opens")
        for op in by_acc_opens["_unknown"]:
            print(f"  {op}")

    print("\n== close resolves (global, no account field) ==")
    for c in closes:
        print(f"  {c['ts']} {c['inst']} -> {c['reason']}")
    print("\n== trail floors ==")
    for t in trail_exits:
        print(" ", t)
    return 0


def _margin(sp: dict, inst: str) -> str:
    m = re.search(rf"'{re.escape(inst)}': ([0-9.]+)", sp["margins"])
    return m.group(1) if m else "?"


if __name__ == "__main__":
    raise SystemExit(main())
