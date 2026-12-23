#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare 3 liveable approximations of look-ahead board ranking.

1) Late :55 — rank+fill at close(H); exit at close(next same hour)
2) Prev-H close — rank close(H-1)/close(H-1-24h); fill open(H) (causal shift)
3) Two-phase — open24 Top3 preselect; keep only if still close(H) Top3; fill close(H)

Plus baselines: A open24@open, C look-ahead@open (not liveable).
Compound, deny, cool — same engine as retest_F_live_now.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "retest_F_approx123.json"


def _path_open(maps, inst: str, ts: int, exit_ts: int):
    return bt._path(maps, inst, ts, exit_ts)


def _path_close_to_close(maps, inst: str, ts: int, exit_ts: int):
    """Enter at close(ts), exit at close(exit_ts); SL path = bars in between."""
    m = maps.get(inst) or {}
    if ts not in m or exit_ts not in m:
        return None
    entry = float(m[ts][4])
    if entry <= 0:
        return None
    h = l = entry
    t = ts + bt.HOUR_MS
    while t < exit_ts:
        row = m.get(t)
        if row:
            h = max(h, float(row[2]))
            l = min(l, float(row[3]))
        t += bt.HOUR_MS
    # include exit hour range before its close
    row_x = m.get(exit_ts)
    if row_x:
        h = max(h, float(row_x[2]))
        l = min(l, float(row_x[3]))
        c = float(row_x[4])
    else:
        return None
    if c <= 0:
        return None
    return entry, h, l, c


def _gate_ok(board: dict, deny: set[str]) -> bool:
    rets = board["rets"]
    if len(rets) < 8:
        return False
    vals = list(rets.values())
    if max(vals) - min(vals) < bt.GATES["min_disp"]:
        return False
    btc = rets.get("BTC-USDT-SWAP")
    if bt.GATES["skip_btc_up"] and btc is not None and btc > 0.01:
        return False
    return True


def _pick_from_board(
    board: dict,
    maps,
    ts: int,
    exit_ts: int,
    deny: set[str],
    *,
    path_fn,
    only: set[str] | None = None,
) -> list[dict]:
    if not _gate_ok(board, deny):
        return []
    rets = board["rets"]
    vols = board["vols"]
    losers = sorted(rets.items(), key=lambda x: x[1])[: bt.TOP_N]
    picks: list[dict] = []
    for inst, rr in losers:
        if only is not None and inst not in only:
            continue
        if inst in deny:
            continue
        ar = abs(rr)
        if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
            continue
        if vols.get(inst, 0) < bt.GATES["min_vol"]:
            continue
        path = path_fn(maps, inst, ts, exit_ts)
        if not path:
            continue
        o, h, l, c = path
        picks.append({"inst": inst, "o": o, "h": h, "l": l, "c": c, "ret": rr})
    return picks


def build_mode(panel, *, mode: str, deny: set[str]) -> list[bt.Sess]:
    maps = bt._maps(panel)
    stamps = bt._session_stamps(maps)
    out: list[bt.Sess] = []
    for i, ts in enumerate(stamps):
        exit_ts = bt._exit_same_hour(ts, stamps, i)
        if exit_ts is None:
            continue
        dt = __import__("datetime").datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        if mode == "1_late55":
            board = bt.board_lookahead_close(maps, ts)  # known at :55≈close
            picks = _pick_from_board(
                board, maps, ts, exit_ts, deny, path_fn=_path_close_to_close
            )
        elif mode == "2_prevH":
            board = bt.board_prev_h_close(maps, ts)
            picks = _pick_from_board(
                board, maps, ts, exit_ts, deny, path_fn=_path_open
            )
        elif mode == "3_twophase":
            board_o = bt.board_open24(maps, ts)
            board_c = bt.board_lookahead_close(maps, ts)
            if not _gate_ok(board_o, deny) or not _gate_ok(board_c, deny):
                picks = []
            else:
                pre = {
                    inst
                    for inst, _ in sorted(board_o["rets"].items(), key=lambda x: x[1])[
                        : bt.TOP_N
                    ]
                }
                picks = _pick_from_board(
                    board_c,
                    maps,
                    ts,
                    exit_ts,
                    deny,
                    path_fn=_path_close_to_close,
                    only=pre,
                )
        elif mode == "A_open24":
            board = bt.board_open24(maps, ts)
            picks = _pick_from_board(
                board, maps, ts, exit_ts, deny, path_fn=_path_open
            )
        elif mode == "C_lookahead_open":
            board = bt.board_lookahead_close(maps, ts)
            picks = _pick_from_board(
                board, maps, ts, exit_ts, deny, path_fn=_path_open
            )
        else:
            raise ValueError(mode)
        out.append(
            bt.Sess(
                ts=ts,
                exit_ts=exit_ts,
                bj_hour=dt.hour,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(f"insts={len(panel)} deny={len(deny)}", flush=True)

    modes = [
        ("1_late55_close_fill+deny+cool", "1_late55", True, deny),
        ("2_prevH_close+deny+cool", "2_prevH", True, deny),
        ("3_twophase_open24→close+deny+cool", "3_twophase", True, deny),
        ("A_open24@open+deny+cool", "A_open24", True, deny),
        ("C_lookahead@open+deny+cool (not live)", "C_lookahead_open", True, deny),
    ]

    report: dict = {
        "live": False,
        "name": "F_lookahead_approx_123",
        "note": {
            "1": "rank+fill at close(H); exit close(next same hour)",
            "2": "rank close(H-1)/close(H-1-24h); fill open(H)",
            "3": "open24 Top3 must remain close Top3; fill close(H)",
            "A": "live-like open24 @ open fill",
            "C": "close board @ open fill — look-ahead, not liveable",
        },
        "compound": True,
        "stop_on_eq_le_0": True,
        "variants": {},
    }

    for name, mode, cool, den in modes:
        print(f"\nbuilding {name}…", flush=True)
        sessions = build_mode(panel, mode=mode, deny=den)
        print(
            f"sessions={len(sessions)} "
            f"{sessions[0].day if sessions else '-'}->{sessions[-1].day if sessions else '-'}",
            flush=True,
        )
        print(
            f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} {'min':>8} blew  n_tr  cool",
            flush=True,
        )
        block = {}
        for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            r = bt.windowize(sessions, n, cool=cool)
            block[lab] = r
            print(
                f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
                f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f} {r.get('min_eq', 0):8.1f} "
                f"{str(r.get('blew')):5s} {r.get('n_trade_sessions', 0):4d} "
                f"{r.get('n_skip_cool', 0):4d}",
                flush=True,
            )
        full = bt.simulate_live(sessions, cool=cool)
        full["range"] = f"{sessions[0].day}->{sessions[-1].day}" if sessions else ""
        block["full"] = full
        print(
            f"{'full':>4} {full.get('equity_end', 0):10.1f} {full.get('pnl', 0):10.1f} "
            f"{full.get('ret_pct', 0):8.1f} {full.get('dd', 0):6.2f} {full.get('min_eq', 0):8.1f} "
            f"{str(full.get('blew')):5s} {full.get('n_trade_sessions', 0):4d} "
            f"{full.get('n_skip_cool', 0):4d}",
            flush=True,
        )
        report["variants"][name] = block

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
