"""Summarize mopi v3.3 BT result dict for CLI / notebooks."""
from __future__ import annotations

from typing import Any


def summarize(result: dict[str, Any]) -> str:
    p = result.get("parity") or {}
    lines = [
        f"equity {result.get('seed_equity')} -> {result.get('equity_end')} "
        f"pnl={result.get('pnl')} dd={result.get('max_dd_pct')}% "
        f"dd_mtm={result.get('max_dd_mtm_pct')}%",
        f"enter={result.get('n_entries')} tp1={result.get('n_tp1')} "
        f"tp2={result.get('n_tp2')} sl={result.get('n_sl')} flat={result.get('n_flat')}",
        "aligned: " + ", ".join(p.get("aligned") or []),
        "approx: " + "; ".join(p.get("approx") or []),
        "not_done: " + ", ".join(p.get("not_done") or []),
    ]
    return "\n".join(lines)
