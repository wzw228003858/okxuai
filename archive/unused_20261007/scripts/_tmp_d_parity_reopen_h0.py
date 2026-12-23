# -*- coding: utf-8 -*-
"""Stop D, close leftover SWAP pos, clear H0 wave, restart for parity reopen."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import run_live_book as rlb  # noqa: E402


def kill_d() -> None:
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match 'run_live_D' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }"
    )
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
    )
    print("kill out:", (r.stdout or "").strip(), (r.stderr or "").strip())
    time.sleep(2)
    lock = ROOT / "runs" / "live_board_D.lock"
    for _ in range(5):
        if not lock.exists():
            break
        try:
            lock.unlink()
            print("unlocked")
            break
        except Exception as e:
            print("lock busy", e)
            time.sleep(1)


def main() -> int:
    print("1) stop D")
    kill_d()

    print("2) trader")
    tr = rlb._build_book_trader(
        "D",
        "D_wzwzh",
        ROOT / "accounts" / "D_wzwzh.env",
        dry=False,
        recommend_path=ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json",
    )

    raw = tr.client.get_positions(inst_type="SWAP")
    print("raw type", type(raw), "keys", list(raw)[:8] if isinstance(raw, dict) else "")
    data = raw.get("data") if isinstance(raw, dict) else raw
    if not isinstance(data, list):
        data = []
    open_pos = [p for p in data if abs(float(p.get("pos") or 0)) > 1e-12]
    print("open_pos", len(open_pos))
    for p in open_pos:
        print(
            " ",
            p.get("instId"),
            "side",
            p.get("posSide"),
            "pos",
            p.get("pos"),
            "mgn",
            p.get("mgnMode"),
        )

    for p in open_pos:
        inst = str(p.get("instId") or "")
        side = str(p.get("posSide") or "net")
        mode = str(p.get("mgnMode") or "cross")
        print("close", inst, side, mode)
        try:
            # try hedge long/short first, then net
            if side in {"long", "short"}:
                r = tr.client.close_position(
                    inst, mgn_mode=mode, pos_side=side, auto_cancel=True
                )
            else:
                r = tr.client.close_position(
                    inst, mgn_mode=mode, pos_side=None, auto_cancel=True
                )
            print("  ok", r)
        except Exception as e:
            print("  fail", e)
            try:
                r2 = tr.client.close_position(
                    inst, mgn_mode=mode, pos_side=None, auto_cancel=True
                )
                print("  net retry ok", r2)
            except Exception as e2:
                print("  net retry fail", e2)

    time.sleep(1.5)
    raw2 = tr.client.get_positions(inst_type="SWAP")
    data2 = raw2.get("data") if isinstance(raw2, dict) else raw2
    left = [
        (p.get("instId"), p.get("posSide"), p.get("pos"))
        for p in (data2 or [])
        if abs(float(p.get("pos") or 0)) > 1e-12
    ]
    print("left after close", left)

    # also flatten via trader helper if state still has legs
    if tr.state.open_legs:
        print("state legs", [(x.get("inst_id"), x.get("side"), x.get("sz")) for x in tr.state.open_legs])
        # force exchange close using known sides
        for leg in list(tr.state.open_legs):
            inst = str(leg.get("inst_id") or "")
            side = str(leg.get("side") or "long")
            try:
                tr.client.close_position(
                    inst, mgn_mode="cross", pos_side=side, auto_cancel=True
                )
                print("state-leg close", inst, side, "ok")
            except Exception as e:
                print("state-leg close", inst, e)

    tr.state.open_legs = []
    tr.state.bj01_waves_done = [
        x for x in list(tr.state.bj01_waves_done or []) if str(x) != "2026-10-02:0"
    ]
    st = dict(tr.state.session_track or {})
    st.pop("2026-10-02_h00", None)
    tr.state.session_track = st
    tr.state.fills_ok_after = 0.0
    tr.state.last_action = "parity_reopen_reset"
    tr.state.last_error = ""
    tr._save_state()
    print("saved waves", tr.state.bj01_waves_done)

    if left:
        print("ABORT restart: still have positions", left)
        return 2

    print("3) restart D")
    subprocess.Popen(["cmd", "/c", "start", "/MIN", "start_D.cmd"], cwd=str(ROOT))
    time.sleep(12)
    log = (ROOT / "runs" / "live_board_D.log").read_text(encoding="utf-8", errors="replace")
    for ln in log.splitlines()[-40:]:
        if any(
            k in ln
            for k in (
                "book=D start",
                "bj01",
                "LONG ",
                "SHORT ",
                "flatten",
                "entered",
                "action=",
                "parity",
            )
        ):
            print(ln)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
