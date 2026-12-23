#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Oldpath baseline 1m refill (+ optional legacy base/1H sidecar); write ledger after each month.

Baseline (A a5g05_cs2_mfb10 / C t03_a7g15_1m):
  - kind=1m   → F_OLDPATH_1M_{A,C}_SEED.json（主流 day_open+现价+盯市均 1m）— 现网主基线
  - kind=ugl_dom → F_OLDPATH_UGL_DOM_{A,C}_SEED.json（日开涨达标且冻涨可开明显强于冻跌→开多，否则不开）
  - kind=ugs/ugl/ull/uls → 已踢旁轨（sidecar 仍可写，不进主表）
  - kind=1s   → 附录对照（已踢；F_OLDPATH_1S_*）
  - kind=base → F_OLDPATH_RETEST_{A,C}_SEED.json (1H majors; 已踢出主格，仅附录)

Backup livebug_short: fill missing months into F_BACKUP_LIVEBUG_{A,C}_SEED.json.

After each finished job: patch sidecar + rebuild A/C ledgers.

  python scripts/_bt_oldpath_retest_and_backup_fill.py
  BT_WORKERS=5 BT_PARALLEL_KINDS=1 BT_BOOKS=A BT_KINDS=1m,ugl_dom BT_WINDOWS=jan24 python scripts/_bt_oldpath_retest_and_backup_fill.py
  BT_WORKERS=2 BT_BOOKS=A,C BT_KINDS=1m,ugl_dom python scripts/_bt_oldpath_retest_and_backup_fill.py
  BT_WINDOWS=jan24,feb24  # optional subset
  # Wipe+refill: touch runs/bt_flows/F_WIPE_AC_MONTHS && BT_REFILL=1 BT_KINDS=1m,ugl_dom ...
  # BT_PARALLEL_KINDS=1 → all kinds in a month run together (match workers to #stars).

Within each month: run kinds in order base→1m→ugl_dom→ugs→…→bug (if requested) — avoids API contention.
Parity: compound eq*0.95/8 seed500; full USDT-SWAP; IntraBarResolver(offline=False).
A/C 独立优化：BT_BOOKS=A 或 C 可只跑一边。
"""
from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from _ledger_dd_util import max_dd_from_daily  # noqa: E402
from _rebuild_stars_ledger import MONTHS  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(6, max(2, _cpu - 2)))
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
ROUND = str(os.environ.get("BT_OLDPATH_ROUND") or "oldpath_retest_backup_fill")
TAG = f"F_flip05_sl10_{ROUND}_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"
REFILL = os.environ.get("BT_REFILL", "").strip() in {"1", "true", "True"}

BOOKS = [
    x.strip().upper()
    for x in str(os.environ.get("BT_BOOKS") or "A,C").split(",")
    if x.strip()
]
KINDS = {
    x.strip().lower()
    for x in str(os.environ.get("BT_KINDS") or "1m").split(",")
    if x.strip()
}

_MONTH_NUM = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

from okxuai.f_major_up import (
    apply_spec_to_bt_kwargs,
    get_spec,
)

BASE_A = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    # 2026-09-27 基线1m 上线：divx 1.5% + mfb 0.8%（过夜 R4+R5，只挂 A）
    "major_flat_min_btc": 0.008,
    "div_exit_thr": 0.015,
    "div_entry_thr": 0.015,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
    "day_flow_btc_thr": 0.01,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_regime_tight_block_entry": True,
    "flat_loss_bj_open": True,
    "majors_ref": "both",
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
    # 1H base / legacy: thr_no_entry via flag (no majors fine)
    "major_up_thr_no_entry": True,
}
BASE_C = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": True,
    "majors_ref": "both",
    "day_regime_tight_block_entry": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "short_sl_board_cool_bj_day": True,
    "flat_loss_bj_open": True,
    "major_flat_short_cool_h": 2.0,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.015,
    "major_up_thr_no_entry": True,
}

# variant_tag → (book, kind, ledger_star, force_entry_short)
VARIANT_META: dict[str, tuple[str, str, str, bool]] = {}
VARIANTS: list[tuple[str, dict]] = []


def _add_book_variants(
    book: str,
    base: dict,
    *,
    star_1m: str,
    star_fn,
) -> None:
    """Register exclusive major_up kinds from okxuai.f_major_up (no flag soup)."""
    if "base" in KINDS:
        tag = f"{book}_oldpath"
        VARIANTS.append((tag, {**base}))
        VARIANT_META[tag] = (book, "base", star_1m if book == "A" else star_fn(""), False)
    for kind in ("1m", "1s", "ugl_dom", "ugs", "ugl", "ull", "uls"):
        if kind not in KINDS:
            continue
        tag = f"{book}_oldpath_{kind}"
        ov = apply_spec_to_bt_kwargs(base, get_spec(kind))
        VARIANTS.append((tag, ov))
        star = star_1m if (book == "A" and kind == "1m") else star_fn(kind)
        VARIANT_META[tag] = (book, kind, star, False)


if "A" in BOOKS:
    _add_book_variants(
        "A",
        BASE_A,
        star_1m="a5g05_cs2_mfb10",
        star_fn=lambda k: "a5g05_cs2_mfb10",  # A cool column = kind; star stem shared
    )
    if "bug" in KINDS:
        VARIANTS.append(("A_live_bug_short", {**BASE_A, "force_entry_short": True}))
        VARIANT_META["A_live_bug_short"] = (
            "A",
            "bug",
            "a5g05_cs2_mfb10_livebug_short",
            True,
        )
if "C" in BOOKS:
    _add_book_variants(
        "C",
        BASE_C,
        star_1m="t03_a7g15_1m",
        star_fn=lambda k: f"t03_a7g15_{k}" if k else "t03_a7g15",
    )
    if "bug" in KINDS:
        VARIANTS.append(("C_live_bug_short", {**BASE_C, "force_entry_short": True}))
        VARIANT_META["C_live_bug_short"] = (
            "C",
            "bug",
            "t03_a7g15_livebug_short",
            True,
        )

def _label_to_window(lab: str) -> tuple[str, str, str]:
    mon = lab[:3].lower()
    yy = int(lab[3:])
    year = 2000 + yy
    m = _MONTH_NUM[mon]
    start = f"{year:04d}-{m:02d}-01"
    if m == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{m + 1:02d}-01"
    return lab, start, end


_win_env = os.environ.get("BT_WINDOWS", "").strip()
if _win_env:
    _labs = [x.strip() for x in _win_env.split(",") if x.strip()]
else:
    _labs = list(MONTHS)
WINDOWS = [_label_to_window(m) for m in _labs]

_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _rel(p: str | Path) -> str:
    pp = Path(p)
    try:
        return str(pp.resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(pp).replace("\\", "/")


def _load_stack() -> dict:
    rec = json.loads(REC_PATH.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))
    stack.setdefault("min_vol", 20_000_000.0)
    stack.setdefault("max_abs_ret", float(gates.get("max_abs_ret") or 0.0))
    return stack


def _load_json(path: Path) -> dict | list:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _seed_known_retests() -> None:
    """Seed mar24/jul26 A retests already measured into sidecar (overwrite / side)."""
    known = [
        (
            "mar24",
            FLOW / "F_flip05_sl10_oldpath_mar24_check.json",
            FLOW / "F_flip05_sl10_oldpath_check_a5g05_cs2_mfb10_mar24_daily.csv",
        ),
        (
            "jul26",
            FLOW / "F_flip05_sl10_oldpath_jul26_check.json",
            FLOW / "F_flip05_sl10_oldpath_check_a5g05_cs2_mfb10_jul26_daily.csv",
        ),
    ]
    sc_path = FLOW / "F_OLDPATH_RETEST_A_SEED.json"
    sc = _load_json(sc_path)
    if not isinstance(sc, dict):
        sc = {}
    star = "a5g05_cs2_mfb10"
    cools = sc.setdefault(star, {})
    months = cools.setdefault("", {})
    changed = False
    for lab, jp, daily in known:
        if not jp.exists():
            continue
        row = _load_json(jp)
        if not isinstance(row, dict) or row.get("equity_end") is None:
            continue
        eq = float(row["equity_end"])
        dd = max_dd_from_daily(daily) if daily.exists() else None
        srcs = [_rel(jp)]
        if daily.exists():
            srcs.append(_rel(daily))
        cell: dict = {"eq": round(eq, 1), "src": srcs}
        if dd is not None:
            cell["dd"] = float(dd)
        months[lab] = cell  # overwrite retest if present
        changed = True
    if changed:
        _write_json(sc_path, sc)
        _log(f"seeded known A retests → {sc_path.name}")


def _sidecar_paths(book: str, kind: str) -> Path:
    if kind == "base":
        return FLOW / f"F_OLDPATH_RETEST_{book}_SEED.json"
    if kind == "1m":
        return FLOW / f"F_OLDPATH_1M_{book}_SEED.json"
    if kind == "1s":
        return FLOW / f"F_OLDPATH_1S_{book}_SEED.json"
    if kind == "ugs":
        return FLOW / f"F_OLDPATH_UGS_{book}_SEED.json"
    if kind == "ugl":
        return FLOW / f"F_OLDPATH_UGL_{book}_SEED.json"
    if kind == "ull":
        return FLOW / f"F_OLDPATH_ULL_{book}_SEED.json"
    if kind == "uls":
        return FLOW / f"F_OLDPATH_ULS_{book}_SEED.json"
    if kind == "ugl_dom":
        return FLOW / f"F_OLDPATH_UGL_DOM_{book}_SEED.json"
    return FLOW / f"F_BACKUP_LIVEBUG_{book}_SEED.json"


def _patch_sidecar(r: dict) -> None:
    """Write one finished month into the right sidecar (1H / 1s / ugs/ugl/ull / backup)."""
    vtag = str(r.get("variant") or "")
    lab = str(r.get("label") or "")
    meta = VARIANT_META.get(vtag)
    if not meta or r.get("error") or r.get("equity_end") is None:
        return
    book, kind, star, _force = meta
    eq = float(r["equity_end"])
    daily = r.get("daily_path")
    dd = None
    srcs = [_rel(OUT)]
    if daily:
        srcs.append(_rel(daily))
        dd = max_dd_from_daily(daily)
    if dd is None and r.get("max_dd") is not None:
        dd = float(r["max_dd"])
    cell: dict = {"eq": round(eq, 1), "src": srcs}
    if dd is not None:
        cell["dd"] = float(dd)

    path = _sidecar_paths(book, kind)
    sc = _load_json(path)
    if not isinstance(sc, dict):
        sc = {}

    if kind == "base":
        if book == "A":
            sc.setdefault(star, {}).setdefault("", {})[lab] = cell
        else:
            sc.setdefault(star, {})[lab] = cell
    elif kind in {"1m", "1s", "ugs", "ugl", "ull", "uls", "ugl_dom"}:
        # A: star → cool → month; C: star → month
        if book == "A":
            sc.setdefault(star, {}).setdefault(kind, {})[lab] = cell
        else:
            sc.setdefault(star, {})[lab] = cell
    else:
        if book == "A":
            sc.setdefault(star, {}).setdefault("", {})[lab] = cell
        else:
            sc.setdefault(star, {})[lab] = cell
    _write_json(path, sc)
    _log(f"SIDECAR {kind} {book} {star}/{lab} eq={eq:.1f} → {path.name}")


def _rebuild_ledgers() -> None:
    for script in ("_rebuild_stars_ledger.py", "_rebuild_c_stars_ledger.py"):
        cmd = [sys.executable, str(ROOT / "scripts" / script)]
        try:
            subprocess.run(cmd, cwd=str(ROOT), check=False, timeout=180)
        except Exception as e:
            _log(f"rebuild warn {script}: {e}")


def _done_keys_from_sidecars() -> set[str]:
    """Skip months already in sidecars unless BT_REFILL=1."""
    done: set[str] = set()
    if REFILL:
        return done
    # A base 1H
    sc = _load_json(FLOW / "F_OLDPATH_RETEST_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("") or {})
    for lab in months:
        done.add(f"A_oldpath/{lab}")
    # A 1m (living baseline)
    sc = _load_json(FLOW / "F_OLDPATH_1M_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("1m") or {})
    if not months and isinstance(sc.get("a5g05_cs2_mfb10"), dict):
        months = {
            k: v
            for k, v in (sc.get("a5g05_cs2_mfb10") or {}).items()
            if k in {m[0] for m in WINDOWS} or (isinstance(v, dict) and "eq" in v)
        }
    for lab in months:
        done.add(f"A_oldpath_1m/{lab}")
    # A 1s (kicked appendix)
    sc = _load_json(FLOW / "F_OLDPATH_1S_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("1s") or {})
    for lab in months:
        done.add(f"A_oldpath_1s/{lab}")
    # A ugs
    sc = _load_json(FLOW / "F_OLDPATH_UGS_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("ugs") or {})
    for lab in months:
        done.add(f"A_oldpath_ugs/{lab}")
    # A ugl
    sc = _load_json(FLOW / "F_OLDPATH_UGL_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("ugl") or {})
    for lab in months:
        done.add(f"A_oldpath_ugl/{lab}")
    # A ull
    sc = _load_json(FLOW / "F_OLDPATH_ULL_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("ull") or {})
    for lab in months:
        done.add(f"A_oldpath_ull/{lab}")
    # A uls
    sc = _load_json(FLOW / "F_OLDPATH_ULS_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("uls") or {})
    for lab in months:
        done.add(f"A_oldpath_uls/{lab}")
    # A ugl_dom
    sc = _load_json(FLOW / "F_OLDPATH_UGL_DOM_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10") or {}).get("ugl_dom") or {})
    for lab in months:
        done.add(f"A_oldpath_ugl_dom/{lab}")
    # C base 1H
    sc = _load_json(FLOW / "F_OLDPATH_RETEST_C_SEED.json")
    months = sc.get("t03_a7g15") or {}
    for lab in months:
        done.add(f"C_oldpath/{lab}")
    # C 1m (living baseline)
    sc = _load_json(FLOW / "F_OLDPATH_1M_C_SEED.json")
    months = sc.get("t03_a7g15_1m") or {}
    for lab in months:
        done.add(f"C_oldpath_1m/{lab}")
    # C 1s (kicked appendix)
    sc = _load_json(FLOW / "F_OLDPATH_1S_C_SEED.json")
    months = sc.get("t03_a7g15_1s") or {}
    for lab in months:
        done.add(f"C_oldpath_1s/{lab}")
    # C ugs
    sc = _load_json(FLOW / "F_OLDPATH_UGS_C_SEED.json")
    months = sc.get("t03_a7g15_ugs") or {}
    for lab in months:
        done.add(f"C_oldpath_ugs/{lab}")
    # C ugl
    sc = _load_json(FLOW / "F_OLDPATH_UGL_C_SEED.json")
    months = sc.get("t03_a7g15_ugl") or {}
    for lab in months:
        done.add(f"C_oldpath_ugl/{lab}")
    # C ull
    sc = _load_json(FLOW / "F_OLDPATH_ULL_C_SEED.json")
    months = sc.get("t03_a7g15_ull") or {}
    for lab in months:
        done.add(f"C_oldpath_ull/{lab}")
    # C uls
    sc = _load_json(FLOW / "F_OLDPATH_ULS_C_SEED.json")
    months = sc.get("t03_a7g15_uls") or {}
    for lab in months:
        done.add(f"C_oldpath_uls/{lab}")
    # C ugl_dom
    sc = _load_json(FLOW / "F_OLDPATH_UGL_DOM_C_SEED.json")
    months = sc.get("t03_a7g15_ugl_dom") or {}
    for lab in months:
        done.add(f"C_oldpath_ugl_dom/{lab}")
    # A backup
    sc = _load_json(FLOW / "F_BACKUP_LIVEBUG_A_SEED.json")
    months = ((sc.get("a5g05_cs2_mfb10_livebug_short") or {}).get("") or {})
    for lab in months:
        done.add(f"A_live_bug_short/{lab}")
    for lab in ("may24", "jan25", "jan24"):
        done.add(f"A_live_bug_short/{lab}")
    # C backup
    sc = _load_json(FLOW / "F_BACKUP_LIVEBUG_C_SEED.json")
    months = sc.get("t03_a7g15_livebug_short") or {}
    for lab in months:
        done.add(f"C_live_bug_short/{lab}")
    done.add("C_live_bug_short/jan25")
    return done


def _load_done() -> dict[str, dict]:
    done: dict[str, dict] = {}
    if OUT.exists():
        try:
            rows = json.loads(OUT.read_text(encoding="utf-8"))
            if isinstance(rows, list):
                for r in rows:
                    if not isinstance(r, dict) or r.get("error"):
                        continue
                    if r.get("equity_end") is None:
                        continue
                    k = str(r.get("key") or "")
                    if k:
                        done[k] = r
        except Exception:
            pass
    return done


def _init(keep_ms: int, last_ms: int, stack: dict) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    # Ensure fine-bar mode survives Windows ProcessPool spawn.
    fine = str(os.environ.get("BT_FINE_BAR") or "").strip()
    if fine:
        os.environ["BT_FINE_BAR"] = fine
        print(f"  [init] BT_FINE_BAR={fine}", flush=True)
    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") if stack.get("min_vol") is not None else 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(
            stack.get("max_abs_ret") if stack.get("max_abs_ret") is not None else 0.0
        ),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = float(MIN_EQ)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    # Accuracy-neutral: bulk-warm BTC/ETH/SOL 1m once so fine-track last/day_open
    # hit disk/RAM instead of per-hour HTTP (SOL jan24 was ~empty → crawl).
    # Skip when init span is multi-month — parent warms per month; a 2y warm hangs.
    _span_h = max(0, (int(last_ms) - int(keep_ms)) // max(1, int(bt.HOUR_MS)))
    if _span_h > 40 * 24:
        print(
            f"  [init] majors 1m warm skip (span_h={_span_h}; parent per-month warm)",
            flush=True,
        )
    else:
        try:
            ib.warm_1m_range(
                ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"],
                int(keep_ms) - bt.DAY_MS,
                int(last_ms) + bt.HOUR_MS,
            )
        except Exception as e:
            print(f"  [init] majors 1m warm warn: {e}", flush=True)
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, stack=stack)


def _majors_fine_stub() -> dict:
    """Fine-track flag: BTC/ETH/SOL keys present; day_open/现价均 HTTP 拉 1s，不预载 1m。"""
    return {
        "BTC-USDT-SWAP": {},
        "ETH-USDT-SWAP": {},
        "SOL-USDT-SWAP": {},
    }


def _job(item: tuple) -> dict:
    vtag, overlay, label, start_day, end_day = item
    soft = float(overlay.get("day_flow_btc_thr") or 0.01)
    maps = _WORKER["maps"]
    ib = _WORKER["intrabar"]
    base = _WORKER["stack"]
    t0 = _ms(start_day)
    last = _ms(end_day) - bt.HOUR_MS
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t <= last]
    key = f"{vtag}/{label}"
    if len(stamps) < 24:
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": "too_few",
            "equity_end": 0.0,
        }
    gc.collect()
    sl_v = 0.10
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    print(f"\n===== START {key} =====", flush=True)
    force_short = bool(overlay.get("force_entry_short"))
    use_majors_fine = bool(overlay.get("_majors_fine") or overlay.get("_majors_1m"))
    ov = {
        k: v
        for k, v in (overlay or {}).items()
        if k not in {"force_entry_short", "_majors_1m", "_majors_fine"}
    }
    majors_maps = None
    if use_majors_fine:
        # 细轨标志；bar_ms 由 apply_spec（1m=60s / 1s=1s）决定
        majors_maps = _majors_fine_stub()
    bar_ms = int(ov.get("majors_maps_bar_ms") or (60_000 if use_majors_fine else 60_000))
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=a6.PAST5_COOL_OFF,  # intentional OFF (engine default PAST5_COOL_DEFAULT=True)
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=a6.NO_FIXED_TP_PCT,  # trail-only exits; fixed TP OFF
        sl=sl_v,
        lever=float(LEVER),
        max_slots=8,
        max_hold_h=a6.MAX_HOLD_DISABLED_H,  # time-flat OFF (engine omit-default MAX_HOLD_H=24)
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(base.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
        allow_mid_refill=True,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        majors_maps=majors_maps,
        majors_maps_bar_ms=int(bar_ms),
        force_entry_short=force_short,
        daily_path=daily_path,
        daily_print_tag=f"{vtag}/{label}",
        keep_trades=False,
    )
    kw.update(ov or {})
    try:
        r = a6.simulate_6slot(**kw)
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        eq = float(r.get("equity_end") or 0.0)
        out = {
            "key": key,
            "variant": vtag,
            "label": label,
            "force_entry_short": force_short,
            "majors_1m": use_majors_fine,
            "majors_fine_1s": use_majors_fine,
            "equity_end": eq,
            "pnl": eq - EQ0,
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_sl_short": int(r.get("n_sl_short") or 0),
            "n_trail": int(r.get("n_trail") or 0),
            "max_dd": float(r.get("max_dd") or r.get("dd") or 0.0) or None,
            "daily_path": str(daily_path),
        }
        print(
            f"[OK] {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"enter={out['n_enter']} long={out['n_enter_long']}",
            flush=True,
        )
        return out
    except Exception as e:
        traceback.print_exc()
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": str(e),
            "equity_end": 0.0,
        }


def _save_partial(results: list[dict]) -> None:
    results = sorted(results, key=lambda x: str(x.get("key") or ""))
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


def _assert_btc_history() -> None:
    """Abort early if BTC 1H tip-only (spine would miss 2024)."""
    from okxuai.history import load_stored_candles

    rows = load_stored_candles("BTC-USDT-SWAP", "1H") or []
    if len(rows) < 20_000:
        raise SystemExit(
            f"ABORT: BTC 1H n={len(rows)} tip-only — "
            "run scripts/_tmp_fill_btc.py then retry"
        )
    t0 = int(float(rows[0][0]))
    first = datetime.fromtimestamp(t0 / 1000, BJ)
    if first.year > 2023:
        raise SystemExit(
            f"ABORT: BTC 1H starts {first.date()} — need ≤2023 for oldpath retest; "
            "run scripts/_tmp_fill_btc.py"
        )
    _log(f"BTC 1H ok n={len(rows)} first={first.date()}")


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    wipe = (FLOW / "F_WIPE_AC_MONTHS").exists()
    _assert_btc_history()
    if not wipe:
        _seed_known_retests()
    _rebuild_ledgers()

    stack = _load_stack()
    done_rows = _load_done()
    skip_keys = _done_keys_from_sidecars() | set(done_rows.keys())

    jobs = []
    for vtag, ov in VARIANTS:
        for lab, s, e in WINDOWS:
            key = f"{vtag}/{lab}"
            if not REFILL and key in skip_keys:
                continue
            jobs.append((vtag, ov, lab, s, e))

    keep_ms = _ms(WINDOWS[0][1])
    last_ms = _ms(WINDOWS[-1][2]) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in VARIANTS]} months={len(WINDOWS)} "
        f"skip={len(skip_keys)} refill={int(REFILL)} wipe={int(wipe)}"
    )
    if not jobs:
        _log("nothing to run (all months already in sidecars)")
        _rebuild_ledgers()
        return 0

    results: list[dict] = [] if REFILL else list(done_rows.values())
    # Month-by-month: finish all variants for one label, then write ledger
    by_month: dict[str, list] = {}
    for j in jobs:
        by_month.setdefault(j[2], []).append(j)

    def _kind_of(job: tuple) -> str:
        meta = VARIANT_META.get(job[0]) or ("", "base", "", False)
        return str(meta[1] or "base")

    # Prefer base(1H) before 1m within a month to cut OKX/disk contention.
    # BT_PARALLEL_KINDS=1 → submit whole month batch at once (e.g. 5 kinds × 5 workers).
    _kind_order = ("base", "1m", "1s", "ugl_dom", "ugs", "ugl", "ull", "uls", "bug")
    _parallel_kinds = os.environ.get("BT_PARALLEL_KINDS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    # Parent warm moved into per-month loop — spanning jan24..aug26 1m was a hang.
    _skip_parent_warm = os.environ.get("BT_SKIP_PARENT_WARM", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    def _warm_majors_month(lab: str, start: str, end: str) -> None:
        if _skip_parent_warm:
            return
        if not any(
            bool((ov or {}).get("_majors_fine") or (ov or {}).get("_majors_1m"))
            for _, ov in VARIANTS
        ):
            return
        try:
            from bt_intrabar import IntraBarResolver

            t0 = _ms(start)
            t1 = _ms(end) - bt.HOUR_MS
            _ibw = IntraBarResolver(
                offline=False, keep_from_ms=t0 - bt.DAY_MS, http_workers=4
            )
            _ibw.warm_1m_range(
                ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"],
                int(t0) - bt.DAY_MS,
                int(t1) + bt.HOUR_MS,
            )
            try:
                _ibw.drop_cache()
            except Exception:
                pass
            del _ibw
            gc.collect()
            _log(f"majors 1m warm done (parent {lab})")
        except Exception as e:
            _log(f"majors 1m warm warn ({lab}): {e}")

    with ProcessPoolExecutor(
        max_workers=WORKERS,
        initializer=_init,
        initargs=(keep_ms, last_ms, stack),
    ) as ex:
        for lab in _labs:
            batch = by_month.get(lab) or []
            if not batch:
                continue
            # Warm only this month's 1m tip (not full multi-month span).
            win = next((w for w in WINDOWS if w[0] == lab), None)
            if win:
                _warm_majors_month(lab, win[1], win[2])
            month_ok = 0
            kind_batches: list[tuple[str, list]] = []
            if _parallel_kinds:
                kind_batches.append(("all", list(batch)))
            else:
                for kind in _kind_order:
                    sub = [j for j in batch if _kind_of(j) == kind]
                    if sub:
                        kind_batches.append((kind, sub))
            for kind_lab, sub in kind_batches:
                _log(
                    f"MONTH start {lab} kind={kind_lab} jobs={len(sub)} "
                    f"(of {len(batch)}; workers={WORKERS})"
                )
                futs = {ex.submit(_job, j): j for j in sub}
                for fut in as_completed(futs):
                    r = fut.result()
                    results = [x for x in results if x.get("key") != r.get("key")]
                    results.append(r)
                    _save_partial(results)
                    if r.get("error"):
                        _log(f"ERR {r.get('key')} {r.get('error')}")
                    else:
                        month_ok += 1
                        _log(
                            f"OK {r.get('key')} eq={r.get('equity_end'):.1f} "
                            f"pnl={r.get('pnl'):+.1f} enter={r.get('n_enter')} "
                            f"long={r.get('n_enter_long')}"
                        )
                        _patch_sidecar(r)
                _rebuild_ledgers()
            _log(f"MONTH done {lab} ok={month_ok}/{len(batch)} → ledger written")

    results.sort(key=lambda x: str(x.get("key") or ""))
    _save_partial(results)
    lines = [
        f"# {TAG}",
        f"eq0={EQ0} min_eq={MIN_EQ} baseline 1s refill (1H可选附录)",
        "parity: compound eq*0.95/8; full USDT-SWAP; IntraBar offline=False;",
        "1s track: day_open/现价/divx/盯市均强制 HTTP 短窗 1s；禁止回落 1m/1H；",
        f"workers={WORKERS} jobs_ran={len(jobs)} rows={len(results)} wipe={int(wipe)}",
        "",
        f"{'key':<36} {'eq':>8} {'pnl':>8} {'ent':>5} {'long':>5}",
    ]
    for r in results:
        if r.get("error"):
            lines.append(f"{r.get('key'):<36} ERR {r.get('error')}")
            continue
        lines.append(
            f"{r.get('key'):<36} {float(r.get('equity_end') or 0):>8.1f} "
            f"{float(r.get('pnl') or 0):>+8.1f} {int(r.get('n_enter') or 0):>5} "
            f"{int(r.get('n_enter_long') or 0):>5}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    _rebuild_ledgers()
    _log(f"DONE wrote {OUT.name} + {TXT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
