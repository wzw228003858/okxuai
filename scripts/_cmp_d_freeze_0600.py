# -*- coding: utf-8 -*-
"""Wait for 2026-10-08 06:00 BJ freeze and compare the board to 1H open/open-6."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(r"D:\okxuai")
LOG = ROOT / "runs" / "live_board_D.log"
FREEZE = ROOT / "runs" / "board_freeze_cache" / "2026-10-08T06_1h.json"
CANDLES = ROOT / "data" / "candles"
OUT = ROOT / "runs" / "logs" / "cmp_d_freeze_0600.txt"
HOUR = datetime(2026, 10, 8, 6, 0, tzinfo=BJ)
HOUR_MS = int(HOUR.timestamp() * 1000)
HOUR_BAR = 3_600_000
PREV6 = HOUR_MS - 6 * HOUR_BAR
PREV1 = HOUR_MS - HOUR_BAR
VOL_FROM = HOUR_MS - 24 * HOUR_BAR
MIN_VOL = 20_000_000.0
LIQUID_N = 250


def now_bj() -> datetime:
    return datetime.now(BJ)


def quote_vol(row: list) -> float:
    try:
        if len(row) > 7 and row[7] not in ("", None):
            return float(row[7])
        if len(row) > 6:
            return float(row[6]) * float(row[4])
    except Exception:
        return 0.0
    return 0.0


def wait_freeze() -> None:
    deadline = datetime(2026, 10, 8, 6, 3, 30, tzinfo=BJ)
    needle = "BOARD FREEZE hour=2026-10-08T06"
    print(f"wait {needle} until {deadline.isoformat()} now={now_bj().isoformat()}", flush=True)
    while now_bj() < deadline:
        try:
            text = LOG.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            print(f"log read {e}", flush=True)
            text = ""
        if needle in text:
            print(f"freeze seen at {now_bj().isoformat()}", flush=True)
            return
        time.sleep(5)
    print(f"timeout at {now_bj().isoformat()}", flush=True)


def log_slice() -> list[str]:
    lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    keep = []
    for ln in lines:
        if "2026-10-08 05:59" in ln or "2026-10-08 06:0" in ln:
            if any(
                k in ln
                for k in (
                    "BOARD t59",
                    "BOARD h00",
                    "BOARD boundary",
                    "BOARD FREEZE",
                    "BOARD 1H",
                    "open_src",
                )
            ):
                keep.append(ln)
    return keep


def load_bt() -> dict[str, dict]:
    out: dict[str, dict] = {}
    files = sorted(CANDLES.glob("*_USDT_SWAP_1H.json"))
    for i, path in enumerate(files, 1):
        inst = path.name[: -len("_1H.json")].replace("_", "-")
        if not inst.endswith("-USDT-SWAP"):
            inst = path.name.replace("_1H.json", "").replace("_", "-")
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        by = {}
        for r in rows:
            try:
                ts = int(float(r[0]))
            except Exception:
                continue
            if VOL_FROM <= ts <= HOUR_MS:
                by[ts] = r
        row_now = by.get(HOUR_MS)
        row_prev = by.get(PREV6)
        if not row_prev:
            continue
        try:
            o_prev = float(row_prev[1])
        except Exception:
            continue
        if o_prev <= 0:
            continue
        src = ""
        o_now = 0.0
        if row_now:
            try:
                o_now = float(row_now[1])
                src = "1h_open"
            except Exception:
                o_now = 0.0
        if o_now <= 0:
            row_c = by.get(PREV1)
            if row_c:
                try:
                    o_now = float(row_c[4])
                    src = "prev_close"
                except Exception:
                    o_now = 0.0
        if o_now <= 0:
            continue
        vol = 0.0
        t = VOL_FROM
        while t < HOUR_MS:
            row = by.get(t)
            if row:
                vol += quote_vol(row)
            t += HOUR_BAR
        if vol < MIN_VOL:
            continue
        out[inst] = {"ret": o_now / o_prev - 1.0, "vol": vol, "o": o_now, "src": src}
        if i % 100 == 0:
            print(f"candles {i}/{len(files)}", flush=True)
    if LIQUID_N > 0 and len(out) > LIQUID_N:
        keep = set(sorted(out, key=lambda k: out[k]["vol"], reverse=True)[:LIQUID_N])
        out = {k: out[k] for k in keep}
    return out


def top(rets: dict[str, float], n: int = 5, reverse: bool = True) -> list[tuple[str, float]]:
    rows = sorted(rets.items(), key=lambda kv: kv[1], reverse=reverse)
    if not reverse:
        rows = [kv for kv in rows if kv[1] < 0][:n]
    else:
        rows = [kv for kv in rows if kv[1] > 0][:n]
    return [(k.split("-")[0], round(v, 6)) for k, v in rows]


def main() -> None:
    wait_freeze()
    time.sleep(2)
    lines = log_slice()
    live = {}
    if FREEZE.exists():
        live = json.loads(FREEZE.read_text(encoding="utf-8"))
    live_rets = {k: float(v) for k, v in (live.get("rets") or {}).items()}
    live_px = {k: float(v) for k, v in (live.get("px") or {}).items()}
    print("loading bt candles", flush=True)
    bt = load_bt()
    bt_rets = {k: v["ret"] for k, v in bt.items()}
    both = sorted(set(live_rets) & set(bt_rets))
    only_live = sorted(set(live_rets) - set(bt_rets))
    only_bt = sorted(set(bt_rets) - set(live_rets))
    diffs = []
    for inst in both:
        d = live_rets[inst] - bt_rets[inst]
        diffs.append((abs(d), d, inst, live_rets[inst], bt_rets[inst], live_px.get(inst), bt[inst]["o"], bt[inst]["src"]))
    diffs.sort(reverse=True)
    n_big = sum(1 for a, *_ in diffs if a > 1e-4)
    lines_out = []
    lines_out.append(f"now {now_bj().isoformat()}")
    lines_out.append(f"hour_ms {HOUR_MS}")
    lines_out.append("--- log ---")
    lines_out.extend(lines[-40:])
    lines_out.append(
        f"live_n {len(live_rets)} bt_n {len(bt_rets)} both {len(both)} "
        f"only_live {len(only_live)} only_bt {len(only_bt)} |dret|>1e-4 {n_big}"
    )
    lines_out.append(f"live_long {top(live_rets)}")
    lines_out.append(f"bt_long {top(bt_rets)}")
    lines_out.append(f"live_short {top(live_rets, reverse=False)}")
    lines_out.append(f"bt_short {top(bt_rets, reverse=False)}")
    lines_out.append("worst diffs inst live_ret bt_ret live_px bt_o bt_src")
    for row in diffs[:12]:
        lines_out.append(
            f"{row[2].split('-')[0]} dret={row[1]:+.6f} live={row[3]:.6f} bt={row[4]:.6f} "
            f"px={row[5]} o={row[6]} src={row[7]}"
        )
    if only_live:
        lines_out.append("only_live " + ",".join(x.split("-")[0] for x in only_live[:20]))
    if only_bt:
        lines_out.append("only_bt " + ",".join(x.split("-")[0] for x in only_bt[:20]))
    text = "\n".join(lines_out) + "\n"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(text, flush=True)


if __name__ == "__main__":
    main()
