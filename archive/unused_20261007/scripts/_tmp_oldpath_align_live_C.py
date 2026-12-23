#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-shot: reset C sidefix sticky long + flatten long legs to oldpath (short book)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)

from run_live_book import BOOK_RECOMMEND, _build_book_trader, discover_book_envs  # noqa: E402


def main() -> int:
    book = "C"
    accounts_dir = ROOT / "accounts"
    rec = ROOT / "runs" / BOOK_RECOMMEND[book]
    os.environ["BOARD_RECOMMEND"] = str(rec)
    os.environ["BOARD_BOOK"] = book

    # Soft-reset sticky side in state files before trader load
    for p in (ROOT / "runs" / "accounts").glob("*/live_board_crush_state.json"):
        if not p.parent.name.upper().startswith("C"):
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        if str(raw.get("hedge_flow_side") or "").lower() == "long":
            raw["hedge_flow_side"] = "short"
            raw["day_regime_tight"] = True
            p.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"reset side long→short: {p}", flush=True)

    found = discover_book_envs(book, accounts_dir)
    if not found:
        print("no C accounts", flush=True)
        return 2
    for account_id, env_path in found:
        tr = _build_book_trader(
            book, account_id, env_path, dry=False, recommend_path=rec
        )
        longs = [leg for leg in list(tr.state.open_legs) if tr._leg_side(leg) == "long"]
        print(
            f"[{account_id}] side={tr.state.hedge_flow_side} "
            f"open={len(tr.state.open_legs)} longs={len(longs)}",
            flush=True,
        )
        if longs:
            n = tr._flatten_legs(longs, "oldpath_align_flat")
            print(f"[{account_id}] flattened longs n={n}", flush=True)
        tr.state.hedge_flow_side = "short"
        tr.state.day_regime_tight = True
        tr._commit({"action": "oldpath_align", "reason": "reset_side_short"})
        print(
            f"[{account_id}] done side={tr.state.hedge_flow_side} "
            f"open={len(tr.state.open_legs)}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
