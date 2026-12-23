#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-line A/C reconcile summary for chat paste."""
from __future__ import annotations

import json
import sys
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"


def main() -> int:
    lines: list[str] = []
    for b in ("A", "C"):
        p = FLOW / f"live_bt_reconcile_{b}_latest.json"
        if not p.exists():
            lines.append(f"{b}: (no latest)")
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        mm = d.get("mismatches") or []
        fp = d.get("freeze_parity") if isinstance(d.get("freeze_parity"), dict) else {}
        fz = ""
        if fp:
            fz = (
                f" freeze={'OK' if fp.get('ok') else 'DRIFT'}"
                f"(n={fp.get('live_n')}/{fp.get('bt_n')} j={fp.get('jaccard')})"
            )
        bit = (
            f"{b}:{'OK' if d.get('ok') else 'FAIL'} "
            f"wall={d.get('ts_bj') or '?'} asof={d.get('asof_bj') or '?'} "
            f"{d.get('account') or '?'} "
            f"act={d.get('live_action')}/{d.get('live_reason')} "
            f"live_open={d.get('live_open_n')} mm={len(mm)}"
            + fz
        )
        if mm:
            bit += f" [{str(mm[0])[:80]}]"
        lines.append(bit)
    print(" | ".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
