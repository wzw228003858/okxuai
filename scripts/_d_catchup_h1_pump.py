# -*- coding: utf-8 -*-
"""One-shot: fill the missed 2026-10-05 H1 PUMP long (user catch-up)."""
from __future__ import annotations

import logging
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

from run_live_book import BOOK_RECOMMEND, _build_book_trader  # noqa: E402

BJ = timezone(timedelta(hours=8))
INST = "PUMP-USDT-SWAP"
SESSION = "2026-10-05_h01"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("d_catchup_pump")


def main() -> int:
    rec = ROOT / "runs" / BOOK_RECOMMEND["D"]
    env = ROOT / "accounts" / "D_wzwzh.env"
    tr = _build_book_trader(
        "D", "D_wzwzh", env, dry=False, recommend_path=rec
    )
    tr._load_state()
    held = {str(x.get("inst_id") or "") for x in (tr.state.open_legs or [])}
    if INST in held:
        log.info("already holding %s, skip", INST)
        return 0
    if not tr._refresh_account_mode():
        log.error("pos mode unavailable")
        return 1
    last = float(tr._last_px_inst(INST) or 0)
    if last <= 0:
        log.error("no last px %s", INST)
        return 1
    eq = float(tr._equity() or 0)
    avail = float(tr._avail_usdt())
    if eq <= 0 or avail < 0:
        log.error("eq/avail fail eq=%s avail=%s", eq, avail)
        return 1
    slot = tr._margin_budget(eq, avail=avail)
    margin = min(slot, max(avail, 0.0) * 0.90)
    sz = tr._size(INST, last, 1, equity=eq, margin_usdt=margin, avail=avail)
    log.info(
        "catchup PUMP long last=%s eq=%.2f avail=%.2f margin=%.2f sz=%s session=%s",
        last,
        eq,
        avail,
        margin,
        sz,
        SESSION,
    )
    if sz <= 0:
        log.error("sz=0")
        return 1
    # Explicit catch-up: do not wait poll_sec after the PONS trail flatten.
    tr.state.fills_ok_after = 0.0
    leg = tr._place_long(INST, last, int(sz), SESSION)
    if not leg:
        log.error("place failed")
        return 1
    d = asdict(leg)
    tr.state.open_legs.append(d)
    tr.state.hedge_flow_side = "long"
    try:
        tr._ensure_open_legs_have_sl()
    except Exception as e:
        log.warning("ensure SL: %s", e)
    tr._track_register(SESSION, [d], shadow=False)
    tr._save_state()
    log.info(
        "catchup ok %s entry=%s sl=%s now=%s",
        INST,
        d.get("entry"),
        d.get("sl"),
        datetime.now(tz=BJ).strftime("%H:%M:%S"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
