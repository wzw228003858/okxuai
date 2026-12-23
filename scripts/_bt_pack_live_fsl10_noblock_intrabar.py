#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网 F_sl10 完整回测包：最近1年 + random12 · 无前3分钟封锁 · 下钻.

Pack mirrors runs/recommend_F_sl10.json + _bt_one_day_eq live path:
  anytime 8slot TP3/SL10 hold18 no_window, min_abs 5%%, displace ON,
  melt17%% block, consec SL 3→12h flat, SL cool 1h, cool/deny OFF,
  entry_block_first=0, entry_block_last=480, compound eq*0.95/8,
  full USDT-SWAP 1H universe, IntraBarResolver drill.

Outputs under runs/bt_flows/live_fsl10_noblock_pack_eq{EQ}/ then zip.
"""
from __future__ import annotations

import gc
import json
import os
import random
import shutil
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 1300)
SEED = int(os.environ.get("BT_R12_SEED") or 20260818)
N_RAND = 12
YEAR = 365 * bt.DAY_MS
MAX_SLOTS = 8
TAG = f"live_fsl10_noblock_intrabar_eq{int(EQ0)}"
OUT_DIR = ROOT / "runs" / "bt_flows" / TAG
ZIP_PATH = ROOT / "runs" / "bt_flows" / f"{TAG}.zip"

_WORKER: dict = {}


def _apply_gates() -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30


def _sim(
    maps: dict,
    stamps: list[int],
    *,
    t0: int,
    t1: int,
    ib: IntraBarResolver,
    daily: Path | None = None,
    keep_trades: bool = False,
) -> dict:
    _apply_gates()
    return a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(t0),
        t1=int(t1),
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_first_sec=0,
        entry_block_last_sec=480,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=keep_trades,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        min_list_age_days=30.0,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
        eod_flat=False,
    )


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - 2 * bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms - bt.DAY_MS, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["t0"] = keep_ms
    _WORKER["t1"] = last_ms


def _job(job: dict) -> dict:
    kind = str(job["kind"])
    maps = _WORKER["maps"]
    stamps_all = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    if kind == "last1y":
        t0 = int(_WORKER["t0"])
        t1 = int(_WORKER["t1"])
        stamps = [t for t in stamps_all if t0 <= t <= t1]
        daily = OUT_DIR / "last1y_daily.csv"
        r = _sim(
            maps,
            stamps,
            t0=stamps[0],
            t1=stamps[-1] + bt.HOUR_MS,
            ib=ib,
            daily=daily,
            keep_trades=False,
        )
        return {
            "kind": kind,
            "range": r.get("range"),
            "pnl": r.get("pnl"),
            "ret_pct": r.get("ret_pct"),
            "equity_end": r.get("equity_end"),
            "equity_end_mtm": r.get("equity_end_mtm"),
            "dd": r.get("dd"),
            "min_eq": r.get("min_eq"),
            "n_enter": r.get("n_enter"),
            "n_tp": r.get("n_tp"),
            "n_sl": r.get("n_sl"),
            "n_maxhold": r.get("n_maxhold"),
            "n_refill_mid": r.get("n_refill_mid"),
            "win_exit_pct": r.get("win_exit_pct"),
            "blew": r.get("blew"),
            "daily": str(daily),
        }
    t0 = int(job["t0"])
    t1 = t0 + YEAR
    stamps = [t for t in stamps_all if t0 <= t <= t1]
    if len(stamps) < 24:
        return {"kind": "r12", "t0": t0, "ok": False, "err": "short_stamps"}
    r = _sim(
        maps,
        stamps,
        t0=stamps[0],
        t1=stamps[-1] + bt.HOUR_MS,
        ib=ib,
        daily=None,
        keep_trades=False,
    )
    return {
        "kind": "r12",
        "t0": t0,
        "ok": True,
        "range": r.get("range"),
        "pnl": r.get("pnl"),
        "ret_pct": r.get("ret_pct"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "n_enter": r.get("n_enter"),
        "blew": r.get("blew"),
    }


def _summ_r12(samples: list[dict]) -> dict:
    ok = [s for s in samples if s.get("ok") is not False and s.get("pnl") is not None]
    pnls = sorted(float(s["pnl"]) for s in ok)
    dds = sorted(float(s.get("dd") or 0) for s in ok)
    n = len(pnls)
    return {
        "n": n,
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in ok if s.get("blew")),
        "med_pnl": round(pnls[n // 2], 2) if n else 0,
        "mean_pnl": round(sum(pnls) / n, 2) if n else 0,
        "min_pnl": round(pnls[0], 2) if n else 0,
        "max_pnl": round(pnls[-1], 2) if n else 0,
        "med_dd": round(dds[n // 2], 2) if n else 0,
        "max_dd": round(dds[-1], 2) if n else 0,
    }


def _zip_pack(report: dict) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    readme = [
        f"# {TAG}",
        "",
        "## Pack",
        "- F_sl10 live: anytime 8slot TP3/SL10 hold18 no_window",
        "- entry_block_first_sec=0 (NO :00-:03 stop)",
        "- entry_block_last_sec=480 (keep live :52-:59 soft gate)",
        "- intrabar drill ON; compound eq*0.95/8",
        f"- seed equity={EQ0}",
        f"- random12 seed={SEED}",
        "",
        "## Windows",
        f"- last1y: {report.get('last1y', {}).get('range')}",
        f"- random12: n={report.get('random12', {}).get('n')} med_pnl={report.get('random12', {}).get('med_pnl')}",
        "",
        "## Parity",
        "- aligned: full 1H universe, live gates (min_abs 5%), displace, melt17, consec SL, SL cool 1h",
        "- approx: BT board=1H open24 (live ticker freeze); no hist Top250; "
        "entry_block_last_require_live not modeled in BT",
        "",
    ]
    (OUT_DIR / "README.md").write_text("\n".join(readme), encoding="utf-8")
    rec = ROOT / "runs" / "recommend_F_sl10.json"
    if rec.exists():
        shutil.copy2(rec, OUT_DIR / "recommend_F_sl10.json")
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in sorted(OUT_DIR.rglob("*")):
            if p.is_file():
                z.write(p, arcname=str(p.relative_to(OUT_DIR.parent)))
    return ZIP_PATH


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(
        f"pack={TAG} eq0={EQ0} first_block=0 last_block=480 drill=ON "
        f"windows=last1y+random12 seed={SEED}",
        flush=True,
    )
    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps0)
    del maps0
    gc.collect()
    last = int(stamps_all[-1])
    t0 = int(last - YEAR)
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    cand = [t for t in stamps_all if t0 <= t <= last - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    print(f"last1y range={rng} r12_starts={len(starts)}", flush=True)

    jobs: list[dict] = [{"kind": "last1y"}]
    for t in starts:
        jobs.append({"kind": "r12", "t0": int(t)})

    cpu = os.cpu_count() or 8
    # RAM: each worker ~1.5–2GB maps+1m cache → leave headroom on 32G
    workers = max(
        1,
        min(int(os.environ.get("BT_WORKERS") or 6), cpu - 2, len(jobs)),
    )
    print(f"jobs={len(jobs)} workers={workers}", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        done = 0
        for fut in as_completed(futs):
            j = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"kind": j.get("kind"), "ok": False, "err": str(e)[:200]}
            rows.append(r)
            done += 1
            if r.get("kind") == "last1y":
                print(
                    f"[{done}/{len(jobs)}] last1y pnl={r.get('pnl')} "
                    f"ret={r.get('ret_pct')}% dd={r.get('dd')} ent={r.get('n_enter')}",
                    flush=True,
                )
            else:
                print(
                    f"[{done}/{len(jobs)}] r12 t0={r.get('t0')} pnl={r.get('pnl')} "
                    f"dd={r.get('dd')} blew={r.get('blew')}",
                    flush=True,
                )

    last1y = next((x for x in rows if x.get("kind") == "last1y"), {})
    r12 = [x for x in rows if x.get("kind") == "r12"]
    r12.sort(key=lambda x: int(x.get("t0") or 0))
    (OUT_DIR / "random12_samples.json").write_text(
        json.dumps(r12, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT_DIR / "last1y.json").write_text(
        json.dumps(last1y, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    report = {
        "tag": TAG,
        "eq0": EQ0,
        "seed_r12": SEED,
        "pack": {
            "name": "F_anytime_8slot_tp3_sl10_hold18_no_window",
            "entry_block_first_sec": 0,
            "entry_block_last_sec": 480,
            "min_abs_ret": 0.05,
            "tp": 0.03,
            "sl": 0.10,
            "max_slots": 8,
            "max_hold_h": 18,
            "drill": "intrabar",
            "sizing": "compound eq*0.95/8",
        },
        "parity": {
            "aligned": [
                "full USDT-SWAP 1H universe",
                "compound sizing",
                "no entry_block_first (no :00-:03)",
                "entry_block_last=480",
                "displace / melt17 / consec SL / SL cool 1h",
                "intrabar TP/SL drill",
            ],
            "approx": [
                "BT board=1H open24 vs live ticker freeze",
                "no hist Top250 snapshots",
                "entry_block_last_require_live not in BT",
            ],
        },
        "last1y": last1y,
        "random12": _summ_r12(r12),
        "random12_samples": r12,
    }
    zip_path = _zip_pack(report)
    print(
        f"DONE last1y pnl={last1y.get('pnl')} ret={last1y.get('ret_pct')}% "
        f"r12 med={report['random12']['med_pnl']} pos={report['random12']['pos']}/"
        f"{report['random12']['n']}",
        flush=True,
    )
    print(f"zip={zip_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
