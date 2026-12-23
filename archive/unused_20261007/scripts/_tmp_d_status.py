# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import run_live_book as rlb  # noqa: E402


def main() -> None:
    r = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
            "Where-Object { $_.CommandLine -match 'run_live_D' } | "
            "ForEach-Object { $_.ProcessId }",
        ],
        capture_output=True,
        text=True,
    )
    print("D pids:", (r.stdout or "").strip())

    tr = rlb._build_book_trader(
        "D",
        "D_wzwzh",
        ROOT / "accounts" / "D_wzwzh.env",
        dry=False,
        recommend_path=ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json",
    )
    raw = tr.client.get_positions(inst_type="SWAP")
    data = raw.get("data") or []
    opens = [p for p in data if abs(float(p.get("pos") or 0)) > 0]
    print("exch opens:")
    for p in opens:
        print(
            " ",
            p.get("instId"),
            p.get("posSide"),
            p.get("pos"),
            "avgPx",
            p.get("avgPx"),
        )
    st = json.loads(
        (ROOT / "runs" / "accounts" / "D_wzwzh" / "live_board_crush_state.json").read_text(
            encoding="utf-8"
        )
    )
    print(
        "state legs",
        [(x.get("inst_id"), x.get("side"), x.get("sz")) for x in st.get("open_legs") or []],
    )
    print("waves", st.get("bj01_waves_done"))
    print("last_action", st.get("last_action"))


if __name__ == "__main__":
    main()
