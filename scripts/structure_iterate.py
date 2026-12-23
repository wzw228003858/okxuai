#!/usr/bin/env python3
"""Structure-draw iterate — ABANDONED (user: 通道/窗体画法无用, switch to box-dense)."""
from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    out = {
        "ts": time.time(),
        "ok": True,
        "alerts": [],
        "mandate": "structure_draw_abandoned",
        "abandoned": True,
        "reason": "user_drop_channel_window_draw; live switched to box-dense+overlay",
        "score": None,
        "dense_on_grind": 0,
        "channel_miss_tip": 0,
    }
    path = ROOT / "runs" / "structure_iterate_status.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
