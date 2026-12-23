#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overnight Strategy-B inverse-insurance autonomy — loop until PASS.

B = A-independent strategy (shared fill engine only). Seed `binv_indep`
(hour_board / long_losers / both_sides / ma5 / hour_btc …). Never seed
hedge_day_open / thr03 / tight stacks (those are Strategy C).

PASS (2026-09-23+ A+C 合亏): each primary loss month HELP
  (B_pnl >= 0.5*|AC_combo|). STRONG = full cover. SYNC (B<500) on 合亏月 → kick.

After each round: loss autopsy + KEEP/TUNE/EVOLVE/KICK/RESTRUCTURE, then gen.
Do not gen from end-eq alone.

Env:
  BT_WORKERS=4
  BT_WINDOWS=may24,apr25,sep24,feb24
  BT_GATE_MODE=ac_combo
  BT_WIN_ORDER=listed
  BT_AUTO_ROUNDS=binv_indep
  BT_AUTO_MAX_GEN=0
  BT_RESUME_FROM=<round>   skip re-seed, autopsy then gen
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from itertools import product  # noqa: F401 — kept for future pack grids
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
PY = sys.executable
SCRIPT = ROOT / "scripts" / "_bt_strategy_b_loop.py"
STATUS = FLOW / "F_stratB_AUTONOMY_STATUS.md"
SUMMARY = FLOW / "F_stratB_AUTONOMY_SUMMARY.json"
LEDGER_REBUILD = ROOT / "scripts" / "_rebuild_b_stars_ledger.py"

SEED_ROUNDS = [
    x.strip()
    for x in str(
        os.environ.get("BT_AUTO_ROUNDS") or "binv_indep"
    ).split(",")
    if x.strip()
]
WINDOWS = str(
    os.environ.get("BT_WINDOWS") or "may24,apr25,sep24,feb24"
)
WORKERS = str(os.environ.get("BT_WORKERS") or "4")
MAX_GEN = int(os.environ.get("BT_AUTO_MAX_GEN") or "0")  # 0 = infinite
EQ0 = 500.0
GATE_MODE = str(os.environ.get("BT_GATE_MODE") or "ac_combo").strip().lower()
# A+C combined PnL (seed 500 each). Negative = 合亏.
AC_COMBO_PNL = {
    "may24": -641.5,
    "apr25": -488.0,
    "sep24": -428.7,
    "feb24": -323.8,
    "aug25": -209.1,
    "aug26": -204.8,
    "may26": -185.7,
    "nov24": -184.8,
    "jul25": -122.2,
    "apr26": -116.1,
    "mar26": -38.7,
}
PRIMARY = [
    x.strip()
    for x in str(WINDOWS).split(",")
    if x.strip() and float(AC_COMBO_PNL.get(x.strip(), 0)) < -1e-9
]
if not PRIMARY:
    PRIMARY = ["may24", "apr25", "sep24", "feb24"]
# Legacy A-crash anchors (only if GATE_MODE=a_crash)
A_JUN = float(os.environ.get("BT_A_JUN_EQ") or 152.84)
A_AUG = float(os.environ.get("BT_A_AUG_EQ") or 336.6)
DRAG_HARD = float(os.environ.get("BT_DRAG_HARD") or 250.0)
COST_FLOOR = EQ0 - DRAG_HARD
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 200)
FAIL_EQ = float(os.environ.get("BT_FAIL_EQ") or 200)
_RESULT_SUFFIX = f"s8_eq{int(EQ0)}_min{int(MIN_EQ)}"

INV_BASE = {
    "majors_ref": "both",
    "day_regime_tight_block_entry": False,
    "major_up_flip_long": False,  # side from independent day_flow, not A's flip hook
    "major_flip_long_min_btc": 0.0,
    "flat_short_on_major_up": True,
    "major_flat_short_cool_h": 2.0,
    "flat_loss_bj_open": False,
    "short_sl_board_cool_bj_day": False,
    "consec_sl_cap": 0,
    "daily_sl_cap": 0,
    "major_flat_only_if_flow_long": False,
}

# Band / thr0-prior / block stacks = A or C territory — kick as live B.
# hedge_day_open* allowed as B side-anchor fix for side_lag (not thr03 clone).
A_FAMILY_MODES = {
    "hedge_band_day_open",
    "hedge_band_day_open_wt",
    "hedge_band_day_open_wths",
    "hedge_band_day_open_hs",
    "hedge_band_day_open_hy",
    "hedge_band_day_open_fl",
    "hedge_band_day_open_flhs",
    "hedge_split_day_open",
    "hedge_split_day_open_flat",
    "block_short_up",
    "flip_long_up",  # prior-day BTC flip = lagging A-adjacent
}


def _ac_cuts(lab: str) -> tuple[float, float] | None:
    pnl = AC_COMBO_PNL.get(lab)
    if pnl is None or pnl >= -1e-9:
        return None
    need = abs(float(pnl))
    return EQ0 + 0.5 * need, EQ0 + need


def _month_flag(lab: str, eq: float) -> str:
    cuts = _ac_cuts(lab)
    if cuts is not None:
        help_eq, strong_eq = cuts
        if eq >= strong_eq - 1e-9:
            return "STRONG"
        if eq >= help_eq - 1e-9:
            return "HELP"
        if eq >= EQ0 - 1e-9:
            return "WEAK"
        return "SYNC"
    if eq >= EQ0 - 1e-9:
        return "BE"
    if eq >= COST_FLOOR - 1e-9:
        return "DRAG"
    return "COST"



def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _write_status(text: str) -> None:
    STATUS.write_text(text, encoding="utf-8")
    print(text, flush=True)


def _load_round(round_id: str) -> list[dict]:
    p = FLOW / f"F_stratB_{round_id}_{_RESULT_SUFFIX}.json"
    if not p.exists():
        # legacy min100 filenames
        alt = FLOW / f"F_stratB_{round_id}_s8_eq500_min100.json"
        p = alt if alt.exists() else p
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def _table(rows: list[dict]) -> dict[str, dict[str, float]]:
    by: dict[str, dict[str, float]] = {}
    for r in rows:
        if r.get("error"):
            continue
        by.setdefault(str(r["variant"]), {})[str(r["label"])] = float(
            r.get("equity_end") or 0
        )
    return by


def _pass_list(by: dict[str, dict[str, float]]) -> list[str]:
    out = []
    for v, eqs in by.items():
        if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
            ok = True
            for lab in PRIMARY:
                if lab not in eqs:
                    ok = False
                    break
                cuts = _ac_cuts(lab)
                if cuts is None:
                    continue
                if float(eqs[lab]) < cuts[0] - 1e-9:
                    ok = False
                    break
            if ok:
                out.append(v)
            continue
        jun = eqs.get("jun26", 0.0)
        aug = eqs.get("aug26", 0.0)
        mar = eqs.get("mar26", 0.0)
        apr = eqs.get("apr26", 0.0)
        if jun <= A_JUN + 1e-9:
            continue
        if aug <= A_AUG + 1e-9:
            continue
        if mar < COST_FLOOR - 1e-9 or apr < COST_FLOOR - 1e-9:
            continue
        out.append(v)
    out.sort(key=lambda v: -_score(by[v]))
    return out


def _score(eqs: dict[str, float]) -> float:
    """Higher = closer to insurance goal."""
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        s = 0.0
        for lab in PRIMARY:
            cuts = _ac_cuts(lab)
            if cuts is None:
                continue
            help_eq, strong_eq = cuts
            combo = abs(float(AC_COMBO_PNL[lab]))
            if lab not in eqs:
                s -= combo * 3.0
                continue
            eq = float(eqs[lab] or 0)
            if eq >= strong_eq - 1e-9:
                s += combo * 2.0
            elif eq >= help_eq - 1e-9:
                s += combo * 1.0 + (eq - help_eq) * 0.5
            elif eq >= EQ0 - 1e-9:
                s += (eq - EQ0) * 0.2
                s -= (help_eq - eq) * 0.5
            else:
                s -= (EQ0 - eq) * 2.0 + combo
        return s
    jun = eqs.get("jun26", 0.0)
    aug = eqs.get("aug26", 0.0)
    mar = eqs.get("mar26", 0.0)
    apr = eqs.get("apr26", 0.0)
    s = 0.0
    s += max(0.0, jun - A_JUN) * 2.0
    s += max(0.0, aug - A_AUG) * 2.0
    s -= max(0.0, A_JUN - jun) * 3.0
    s -= max(0.0, A_AUG - aug) * 3.0
    if mar < COST_FLOOR:
        s -= (COST_FLOOR - mar) * 2.0
    if apr < COST_FLOOR:
        s -= (COST_FLOOR - apr) * 2.0
    s += min(mar, EQ0) * 0.05
    s += min(apr, EQ0) * 0.05
    return s


def _fmt(by: dict[str, dict[str, float]]) -> str:
    labs = list(PRIMARY) if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"} else [
        "jun26",
        "aug26",
        "mar26",
        "apr26",
    ]
    hdr = f"{'variant':<28} " + " ".join(f"{m[:5]:>8}" for m in labs) + "  gate"
    lines = [hdr]
    for v, eqs in sorted(by.items(), key=lambda kv: -_score(kv[1])):
        flags = []
        for lab in labs:
            if lab not in eqs:
                flags.append(f"{lab[:3].upper()}_SKIP")
            else:
                flags.append(f"{lab[:3].upper()}_{_month_flag(lab, float(eqs[lab]))}")
        nums = " ".join(
            f"{float(eqs[m]):8.1f}" if m in eqs else f"{'—':>8}" for m in labs
        )
        lines.append(f"{v:<28} {nums}  {','.join(flags)}")
    return "\n".join(lines)


def _run_round(round_id: str) -> int:
    env = os.environ.copy()
    env["BT_ROUND"] = round_id
    env["BT_WINDOWS"] = WINDOWS
    env["BT_WORKERS"] = WORKERS
    env["BT_GATE_MODE"] = GATE_MODE
    env["BT_WIN_ORDER"] = str(os.environ.get("BT_WIN_ORDER") or "listed")
    env.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
    env.setdefault("BT_EARLY_ELIM", "1")
    env.setdefault("BT_MIN_EQ", str(int(MIN_EQ)))
    env.setdefault("BT_FAIL_EQ", str(int(FAIL_EQ)))
    log = FLOW / f"F_stratB_{round_id}_console.log"
    gate_txt = (
        f"ac_combo HELP=0.5*|combo| on {PRIMARY}"
        if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}
        else f"jun>{A_JUN:.0f} AND aug>{A_AUG:.0f} AND mar/apr>={COST_FLOOR:.0f}"
    )
    _write_status(
        f"# B inverse autonomy (loop-until-PASS)\n\n"
        f"updated: {_now()}\n\n"
        f"## Running `{round_id}`\n"
        f"- windows: `{WINDOWS}`\n"
        f"- workers: {WORKERS}\n"
        f"- gate: {gate_txt}\n"
        f"- **must analyze** LOSS_DIAG before next gen\n"
        f"- log: `{log.as_posix()}`\n"
    )
    with log.open("w", encoding="utf-8") as lf:
        proc = subprocess.run(
            [PY, "-u", str(SCRIPT)],
            cwd=str(ROOT),
            env=env,
            stdout=lf,
            stderr=subprocess.STDOUT,
            check=False,
        )
    return int(proc.returncode)


def _promote(star: str) -> None:
    p = LEDGER_REBUILD
    t = p.read_text(encoding="utf-8")
    t = re.sub(
        r"ACTIVE_B_STARS: list\[str\] = \[.*?\]",
        f'ACTIVE_B_STARS: list[str] = [\n    "{star}",\n]',
        t,
        count=1,
        flags=re.S,
    )
    if "KICKED: list[str] = [" in t and "\n]\n\n# Living B" in t:
        pre, rest = t.split("KICKED: list[str] = [", 1)
        mid, post = rest.split("\n]\n\n# Living B", 1)
        mid_lines = [ln for ln in mid.splitlines() if f'"{star}"' not in ln]
        t = (
            pre
            + "KICKED: list[str] = ["
            + "\n".join(mid_lines)
            + "\n]\n\n# Living B"
            + post
        )
    p.write_text(t, encoding="utf-8")
    t = p.read_text(encoding="utf-8")
    if f'"{star}"' not in t.split("NOTES: dict[str, str] = {", 1)[-1][:3000]:
        t = t.replace(
            "NOTES: dict[str, str] = {\n",
            "NOTES: dict[str, str] = {\n"
            f'    "{star}": "overnight PASS A+C combo cover",\n',
            1,
        )
        p.write_text(t, encoding="utf-8")


def _diagnose(by: dict[str, dict[str, float]]) -> dict[str, str]:
    """What to emphasize next gen based on best scorer."""
    if not by:
        return {"need_cover": "1", "need_side": "1"}
    best_v, best = max(by.items(), key=lambda kv: _score(kv[1]))
    out: dict[str, str] = {"best": best_v, "best_score": f"{_score(best):.1f}"}
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        for lab in PRIMARY:
            if lab not in best:
                out[f"best_{lab}"] = "SKIP"
                out["need_cover"] = "1"
                continue
            eq = float(best[lab] or 0)
            fl = _month_flag(lab, eq)
            out[f"best_{lab}"] = f"{eq:.1f}/{fl}"
            if fl in {"SYNC", "SKIP", "WEAK"}:
                out["need_cover"] = "1"
        for lab in PRIMARY:
            if lab not in best or _month_flag(lab, float(best[lab])) not in {
                "HELP",
                "STRONG",
            }:
                out["fail_month"] = lab
                break
        return out
    out["need_jun"] = "1" if best.get("jun26", 0) <= A_JUN else "0"
    out["need_aug"] = "1" if best.get("aug26", 0) <= A_AUG else "0"
    out["need_drag"] = (
        "1"
        if (best.get("mar26", 0) < COST_FLOOR or best.get("apr26", 0) < COST_FLOOR)
        else "0"
    )
    out["best_jun"] = f"{best.get('jun26', 0):.1f}"
    out["best_aug"] = f"{best.get('aug26', 0):.1f}"
    return out


def _read_daily_worst(path: Path, n: int = 3) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            import csv

            rdr = csv.reader(f)
            next(rdr, None)
            for r in rdr:
                if len(r) < 12:
                    continue
                rows.append(
                    {
                        "day": r[0],
                        "eq": float(r[1]),
                        "pnl": float(r[3]),
                        "ent": int(float(r[8])),
                        "trail": int(float(r[10])),
                        "sl": int(float(r[11])),
                    }
                )
    except Exception:
        return []
    return sorted(rows, key=lambda x: x["pnl"])[:n]


def _load_round_overlays(round_id: str, rows: list[dict]) -> dict[str, dict]:
    """Map variant → overlay from pack JSON or per-row overlay field."""
    out: dict[str, dict] = {}
    pack = FLOW / f"F_stratB_{round_id}_pack.json"
    if pack.exists():
        try:
            raw = json.loads(pack.read_text(encoding="utf-8"))
            for r in raw if isinstance(raw, list) else raw.get("variants") or []:
                if isinstance(r, dict) and r.get("tag"):
                    out[str(r["tag"])] = dict(r.get("overlay") or {})
        except Exception:
            pass
    # static PACKS fallback via loop module is heavy; row overlay is enough
    for r in rows:
        v = str(r.get("variant") or "")
        ov = r.get("overlay")
        if v and isinstance(ov, dict) and v not in out:
            out[v] = dict(ov)
    return out


def _strategy_verdict(v: str, slot: dict, ov: dict) -> tuple[str, str]:
    """Judge strategy destiny from mechanism + month losses.

    Returns (action, reason) where action in:
      KEEP | TUNE | EVOLVE | KICK | RESTRUCTURE

    Months absent from slot['eqs'] were early-elim skipped — never treat
    missing Aug as dead_short / both-crash evidence.
    """
    eqs = slot["eqs"]
    ran_jun = "jun26" in eqs
    ran_aug = "aug26" in eqs
    ran_mar = "mar26" in eqs
    ran_apr = "apr26" in eqs
    jun = float(eqs["jun26"]) if ran_jun else 0.0
    aug = float(eqs["aug26"]) if ran_aug else 0.0
    mar = float(eqs["mar26"]) if ran_mar else 0.0
    apr = float(eqs["apr26"]) if ran_apr else 0.0
    aug_long = int(slot["long"].get("aug26", 0) or 0) if ran_aug else -1
    mode = str(ov.get("day_flow_mode") or "")
    # Band/split/block/prior-flip = C/A clone. day-open sticky is allowed B sidefix.
    a_family = mode in A_FAMILY_MODES or mode.startswith("hedge_band")

    # A-knob strategies are not true B — kick (C territory)
    if a_family:
        return (
            "KICK",
            f"A-family mode=`{mode}` — not a live B/C engine "
            "(use indep hb/ll/both/ma5/hgr/day_or_board); "
            "thr03 paper → REF only",
        )

    # --- A+C 合亏月 gate ---
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        flags = {lab: _month_flag(lab, float(eqs[lab])) for lab in PRIMARY if lab in eqs}
        ran = [lab for lab in PRIMARY if lab in eqs]
        if not ran:
            return "KICK", "no primary 合亏月 ran"
        # all HELP/STRONG
        if all(lab in flags and flags[lab] in {"HELP", "STRONG"} for lab in PRIMARY):
            return "KEEP", "A+C combo: all primary months HELP/STRONG"
        # SYNC on first primary that ran
        first = ran[0]
        fl0 = flags[first]
        long0 = int(slot["long"].get(first, 0) or 0)
        if fl0 == "SYNC":
            if long0 <= 0:
                return (
                    "EVOLVE",
                    f"{first} SYNC + long≈0 — dead_short on 合亏月; seek opposite side",
                )
            return (
                "EVOLVE",
                f"{first} SYNC with longs — wrong side / lag on 合亏月; change side anchor",
            )
        if fl0 == "WEAK":
            # survived first month green but under half-cover; later SYNC?
            later_sync = [lab for lab in ran[1:] if flags.get(lab) == "SYNC"]
            if later_sync:
                return (
                    "TUNE",
                    f"{first} WEAK then {later_sync[0]} SYNC — lift cover / dump-day brakes",
                )
            return (
                "TUNE",
                f"{first} WEAK (< half AC cover) — widen win / tighten dump",
            )
        # HELP on first but fail later
        bad = [lab for lab in ran if flags.get(lab) not in {"HELP", "STRONG"}]
        if bad:
            return (
                "EVOLVE",
                f"{first} HELP but {bad[0]} {flags.get(bad[0])} — desync across 合亏月",
            )
        return "TUNE", f"partial primary run {ran} — continue cover"

    # PASS-shaped independent (need all four months actually run)
    if (
        ran_jun
        and ran_aug
        and ran_mar
        and ran_apr
        and jun > A_JUN
        and aug > A_AUG
        and mar >= COST_FLOOR
        and apr >= COST_FLOOR
    ):
        return "KEEP", "independent engine: both crash HELP, earn not COST"

    # Jun ruin / SYNC → Aug never run
    if ran_jun and not ran_aug and jun <= A_JUN:
        return (
            "KICK",
            "Jun SYNC/ruin — Aug skipped by early-elim "
            "(not evidence of Aug dead_short)",
        )

    if ran_jun and ran_aug and jun <= A_JUN and aug <= A_AUG:
        return "KICK", "independent but both crash SYNC — wrong side engine"

    if ran_jun and jun > A_JUN and not ran_aug:
        return (
            "EVOLVE",
            "Jun HELP but Aug not run (early-elim) — Aug inconclusive; "
            "do not label dead_short",
        )

    if ran_jun and ran_aug and jun > A_JUN and aug <= A_AUG:
        if aug_long <= 0:
            return (
                "EVOLVE",
                "Jun HELP / Aug true dead_short (ran, long≈0) — change side "
                "engine to seek long (not trail widen)",
            )
        return (
            "EVOLVE",
            "Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); "
            "change side anchor, not trail/dsl",
        )

    if ran_aug and ran_jun and aug > A_AUG and jun <= A_JUN:
        return "TUNE", "Aug HELP / Jun weak — tune dump-day exposure on same mode"

    if (
        ran_jun
        and ran_aug
        and jun > A_JUN
        and aug > A_AUG
        and (
            (ran_mar and mar < COST_FLOOR)
            or (ran_apr and apr < COST_FLOOR)
            or not ran_mar
            or not ran_apr
        )
    ):
        if not ran_mar or not ran_apr:
            return (
                "TUNE",
                "crash HELP but earn months not fully run — re-check mar/apr",
            )
        return "TUNE", "crash HELP but earn COST — tighten green-month size/trail"

    return "EVOLVE", "partial independent signal — change mode family or brakes"


def _classify_aug_fail(slot: dict) -> tuple[str, str]:
    """Return (fail_mode, note). AC mode: classify on heaviest primary that ran."""
    eqs = slot["eqs"]
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        ran = [lab for lab in PRIMARY if lab in eqs]
        if not ran:
            return "skipped", "no primary 合亏月 ran — exclude from consensus"
        # Prefer first SYNC/WEAK month as failure mode anchor
        focus = ran[0]
        for lab in ran:
            fl = _month_flag(lab, float(eqs[lab]))
            if fl in {"SYNC", "WEAK"}:
                focus = lab
                break
        eq = float(eqs[focus])
        fl = _month_flag(focus, eq)
        long_n = int(slot["long"].get(focus, 0) or 0)
        if fl in {"HELP", "STRONG"}:
            return "ok", f"{focus} {fl} long={long_n}"
        if long_n <= 0:
            return (
                "dead_short",
                f"{focus} {fl} long={long_n} — true no-long on 合亏月",
            )
        if fl == "WEAK":
            return (
                "side_lag",
                f"{focus} WEAK long={long_n} — under half AC cover (not full SYNC)",
            )
        return (
            "side_lag",
            f"{focus} SYNC long={long_n} — wrong side / lag on 合亏月",
        )
    if "aug26" not in eqs:
        return "skipped", "Aug not run (early-elim) — exclude from Aug consensus"
    aug_eq = float(eqs["aug26"])
    aug_long = int(slot["long"].get("aug26", 0) or 0)
    aug_w = slot["worst"].get("aug26") or []
    if aug_eq > A_AUG:
        return "ok", f"Aug HELP long={aug_long}"
    mid_wash = any(
        x["day"] in {"2026-08-18", "2026-08-19", "2026-08-22"} and x["pnl"] <= -80
        for x in aug_w
    )
    if aug_long <= 0:
        return (
            "dead_short",
            f"ran Aug, long={aug_long} — true no-long / over-gated short",
        )
    if mid_wash:
        return (
            "false_flip",
            f"ran Aug, long={aug_long}, mid-Aug SL wash — chase/flip noise",
        )
    return (
        "side_lag",
        f"ran Aug, long={aug_long}, SYNC with longs — prior/hour side lag "
        "(not dead_short)",
    )


def _loss_diag_round(round_id: str, rows: list[dict]) -> dict:
    """Per-month loss autopsy + strategy destiny. Required before next gen.

    Classifies Aug fail mode (only months actually run):
      skipped     — Aug never run (early-elim); excluded from consensus
      dead_short  — ran Aug, long≈0
      side_lag    — ran Aug, long>0, still SYNC (prior-day/hour lag)
      false_flip  — ran Aug, mid-Aug SL wash with longs
      ok / mixed

    Per-variant actions: KEEP | TUNE | EVOLVE | KICK | RESTRUCTURE
    """
    overlays = _load_round_overlays(round_id, rows)
    by_v: dict[str, dict] = {}
    for r in rows:
        if r.get("error"):
            continue
        v = str(r["variant"])
        lab = str(r["label"])
        slot = by_v.setdefault(
            v,
            {
                "eqs": {},
                "long": {},
                "sl_s": {},
                "worst": {},
                "daily": {},
            },
        )
        slot["eqs"][lab] = float(r.get("equity_end") or 0)
        slot["long"][lab] = int(r.get("n_enter_long") or 0)
        slot["sl_s"][lab] = int(r.get("n_sl_short") or 0)
        dp = r.get("daily_path")
        if dp:
            slot["daily"][lab] = str(dp)
            slot["worst"][lab] = _read_daily_worst(Path(dp), 3)
        if isinstance(r.get("overlay"), dict) and v not in overlays:
            overlays[v] = dict(r["overlay"])

    lines = [
        f"# B loss autopsy + strategy verdict — `{round_id}`",
        "",
        f"updated: {_now()}",
        "",
        "Process: **(1) month loss why → (2) strategy keep/tune/evolve/kick/restructure → "
        "(3) lift together**. Do not gen from end-eq alone.",
        "",
        "Rules: missing month ≠ dead_short; Aug long>0 + SYNC → **side_lag** "
        "(change side anchor, not trail).",
        "",
    ]
    aug_modes: list[str] = []
    verdicts: dict[str, str] = {}
    per_mode: dict[str, str] = {}
    for v, slot in sorted(
        by_v.items(), key=lambda kv: -_score(kv[1]["eqs"])
    ):
        eqs = slot["eqs"]
        ov = overlays.get(v) or {}
        action, reason = _strategy_verdict(v, slot, ov)
        verdicts[v] = action
        mode_s = str(ov.get("day_flow_mode") or "?")
        thr = ov.get("day_flow_btc_thr", "?")
        flip = ov.get("major_up_flip_long", "?")
        min_b = ov.get("major_flip_long_min_btc", "?")
        ran = ",".join(
            lab
            for lab in (PRIMARY if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"} else ("jun26", "aug26", "mar26", "apr26"))
            if lab in eqs
        ) or "(none)"
        lines.append(f"## `{v}`  score={_score(eqs):.1f}  → **{action}**")
        lines.append(f"- reason: {reason}")
        lines.append(f"- ran_months: `{ran}`")
        lines.append(
            f"- structure: mode=`{mode_s}` thr={thr} flip={flip} min_btc={min_b} "
            f"cs={ov.get('consec_sl_cap', 0)} dsl={ov.get('daily_sl_cap', 0)}"
        )
        def _eqf(lab: str) -> str:
            return f"{eqs[lab]:.1f}" if lab in eqs else "—"

        labs_show = list(PRIMARY) if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"} else [
            "jun26", "aug26", "mar26", "apr26"
        ]
        lines.append(
            "- eq " + " ".join(f"{lab}={_eqf(lab)}" for lab in labs_show)
        )
        lines.append(
            "- long "
            + " ".join(
                f"{lab}={slot['long'].get(lab, '—')}" for lab in labs_show
            )
        )
        for lab in labs_show:
            w = slot["worst"].get(lab) or []
            if not w:
                continue
            bits = ", ".join(
                f"{x['day']} {x['pnl']:+.0f}/sl{x['sl']}/ent{x['ent']}" for x in w
            )
            lines.append(f"- worst `{lab}`: {bits}")
        mode, note = _classify_aug_fail(slot)
        per_mode[v] = mode
        if mode != "skipped":
            aug_modes.append(mode)
        lines.append(f"- **aug_fail_mode=`{mode}`** — {note}")
        lines.append("")

    # consensus: only months that actually ran Aug
    counted = [m for m in aug_modes if m not in {"ok", "skipped"}]
    if not counted:
        consensus = "none" if not aug_modes else "ok"
    else:
        # majority; break ties preferring side_lag > false_flip > dead_short > mixed
        from collections import Counter

        c = Counter(counted)
        best_n = max(c.values())
        cands = [m for m, n in c.items() if n == best_n]
        prio = ["side_lag", "false_flip", "dead_short", "mixed"]
        consensus = next((p for p in prio if p in cands), cands[0])

    kick = [v for v, a in verdicts.items() if a == "KICK"]
    evolve = [v for v, a in verdicts.items() if a in {"EVOLVE", "RESTRUCTURE"}]
    tune = [v for v, a in verdicts.items() if a == "TUNE"]
    keep = [v for v, a in verdicts.items() if a == "KEEP"]
    n_skip = sum(1 for m in per_mode.values() if m == "skipped")

    lines.append(f"## Consensus aug_fail_mode = `{consensus}`")
    lines.append(
        f"- counted_ran_aug={len(counted)} skipped_aug={n_skip} "
        f"(skipped excluded from consensus)"
    )
    lines.append(f"- KEEP: {keep or '—'}")
    lines.append(f"- TUNE: {tune or '—'}")
    lines.append(f"- EVOLVE/RESTRUCTURE: {evolve or '—'}")
    lines.append(f"- KICK: {kick or '—'}")
    lines.append("")
    if consensus == "side_lag":
        lines.append(
            "Next lift: **change side anchor** (BJ day-open→now / hour confirm / "
            "gated flip with thr) — **not** trail widen or more dsl. "
            "Survivors with Aug long>0 stay in family; fix lag."
        )
    elif consensus == "dead_short":
        lines.append(
            "Next lift: true no-long after running Aug — evolve toward long-seeking "
            "side engines; kick pure nof. Do not confuse with early-elim skips."
        )
    elif consensus == "false_flip":
        lines.append(
            "Next lift: kick thr=0 chase flip; gated flip up + consec_sl — "
            "not trail widen."
        )
    else:
        lines.append(
            "Next lift: inspect per-variant modes; prefer side-anchor fix when "
            "any side_lag present; do not trail-only."
        )

    text = "\n".join(lines) + "\n"
    out = FLOW / f"F_stratB_{round_id}_LOSS_DIAG.md"
    out.write_text(text, encoding="utf-8")
    print(text, flush=True)
    return {
        "path": str(out),
        "aug_fail_mode": consensus,
        "n": len(by_v),
        "verdicts": verdicts,
        "per_mode": per_mode,
        "kick": kick,
        "evolve": evolve,
        "tune": tune,
        "keep": keep,
    }

def _gen_sidefix_pack(epoch: int, diag: dict[str, str]) -> tuple[str, list[dict]]:
    """side_lag lift: day-open / hour confirm / gated flip — not trail widen."""
    rid = f"binv_sidefix" if epoch <= 0 else f"binv_sidefix_g{epoch}"
    trail = {"trail_arm": 0.05, "trail_gap": 0.01}
    specs: list[tuple[str, dict]] = [
        ("sf_do05", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.005,
        }),
        ("sf_do10", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.01,
        }),
        ("sf_dop05", {
            "day_flow_mode": "hedge_day_open_prior",
            "day_flow_btc_thr": 0.005,
        }),
        ("sf_do05_cs2", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.005,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
        }),
        ("sf_hbtc5", {
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.005,
        }),
        ("sf_hbtc10", {
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.01,
        }),
        ("sf_hgr", {
            "day_flow_mode": "hour_red_short_or_green_long_losers",
            "day_flow_btc_thr": 0.0,
        }),
        ("sf_ll_gf05", {
            "day_flow_mode": "long_losers_up",
            "day_flow_btc_thr": 0.0,
            "major_up_flip_long": True,
            "major_flip_long_min_btc": 0.005,
        }),
        ("sf_ll_gf10", {
            "day_flow_mode": "long_losers_up",
            "day_flow_btc_thr": 0.0,
            "major_up_flip_long": True,
            "major_flip_long_min_btc": 0.01,
        }),
        ("sf_ll_gf05_cs2", {
            "day_flow_mode": "long_losers_up",
            "day_flow_btc_thr": 0.0,
            "major_up_flip_long": True,
            "major_flip_long_min_btc": 0.005,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
        }),
        ("sf_hgr_gf05", {
            "day_flow_mode": "hour_red_short_or_green_long_losers",
            "major_up_flip_long": True,
            "major_flip_long_min_btc": 0.005,
        }),
        ("sf_ma5_gf05", {
            "day_flow_mode": "ma5_slope_side",
            "major_up_flip_long": True,
            "major_flip_long_min_btc": 0.005,
        }),
    ]
    variants: list[dict] = []
    for tag, extra in specs:
        ov = dict(INV_BASE)
        ov.update(trail)
        ov.update(extra)
        ov["majors_ref"] = "both"
        ov["day_regime_tight_block_entry"] = False
        if "major_up_flip_long" not in extra:
            ov["major_up_flip_long"] = False
        variants.append({"tag": tag, "overlay": ov})

    pack_path = FLOW / f"F_stratB_{rid}_pack.json"
    pack_path.write_text(
        json.dumps(
            {
                "epoch": epoch,
                "track": "sidefix",
                "diag": diag,
                "aug_fail_mode": "side_lag",
                "note": (
                    "side_lag fix: BJ day-open / hour confirm / gated flip "
                    "(min_btc). No trail widen. No thr03/band."
                ),
                "variants": variants,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return rid, variants


def _gen_aug_antifalse(epoch: int, diag: dict[str, str]) -> tuple[str, list[dict]]:
    """Generate next B pack from autopsy mode.

    side_lag → day-open / hour confirm / gated flip (not trail).
    Other modes → legacy indep engines with mild brakes.
    """
    mode = str(diag.get("aug_fail_mode") or "mixed")
    if mode == "side_lag":
        return _gen_sidefix_pack(epoch, diag)

    rid = f"binv_g{epoch}"
    # (sfx, day_flow, thr)
    base_specs = [
        ("hb", "hour_board_count", 0.0),
        ("hbk", "hour_board_count_keep", 0.0),
        ("hgr", "hour_red_short_or_green_long_losers", 0.0),
        ("ll", "long_losers_up", 0.0),
        ("llb", "long_losers_both_up", 0.0),
        ("both", "both_sides", 0.0),
        ("bothh", "both_sides_hour", 0.0),
        ("ma5", "ma5_slope_side", 0.0),
        ("hbtc0", "hour_btc_ret", 0.0),
        ("hbtc5", "hour_btc_ret", 0.005),
    ]
    if mode == "false_flip":
        brakes = [(True, 2), (True, 0), (False, 2)]
        trails = [(0.05, 0.01), (0.05, 0.005)]
    elif mode == "dead_short":
        brakes = [(False, 0), (True, 2), (True, 0)]
        trails = [(0.05, 0.01), (0.07, 0.015)]
    else:
        brakes = [(True, 2), (False, 0)]
        trails = [(0.05, 0.01), (0.07, 0.015)]

    variants: list[dict] = []
    seen: set[str] = set()
    bi = 0
    for sfx, df, thr in base_specs:
        for arm, gap in trails:
            if len(variants) >= 12:
                break
            dsl, cs = brakes[bi % len(brakes)]
            bi += 1
            tag = f"g{epoch}_id_{sfx}"
            if dsl:
                tag += "_d2"
            if cs:
                tag += f"_cs{cs}"
            tag += f"_a{int(arm*100)}g{int(gap*1000)}"
            if thr:
                tag += f"_t{int(thr*1000)}"
            if tag in seen:
                continue
            seen.add(tag)
            ov = dict(INV_BASE)
            ov.update(
                {
                    "day_flow_mode": df,
                    "day_flow_btc_thr": float(thr),
                    "trail_arm": float(arm),
                    "trail_gap": float(gap),
                    "majors_ref": "both",
                    "major_up_flip_long": False,
                    "day_regime_tight_block_entry": False,
                }
            )
            if dsl:
                ov["daily_sl_cap"] = 2
                ov["daily_sl_flat"] = True
            if cs > 0:
                ov["consec_sl_cap"] = int(cs)
                ov["consec_sl_cool_h"] = 1.0
                ov["consec_sl_flat"] = True
            variants.append({"tag": tag, "overlay": ov})
        if len(variants) >= 12:
            break

    pack_path = FLOW / f"F_stratB_{rid}_pack.json"
    pack_path.write_text(
        json.dumps(
            {
                "epoch": epoch,
                "track": "indep",
                "diag": diag,
                "aug_fail_mode": mode,
                "note": "indep engines; side_lag should not land here",
                "variants": variants[:12],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return rid, variants[:12]


def _gen_pack(epoch: int, diag: dict[str, str]) -> tuple[str, list[dict]]:
    """Always generate A-independent packs (need_aug or not)."""
    return _gen_aug_antifalse(epoch, diag)


def _save_summary(history: list[dict], epoch: int, note: str) -> None:
    SUMMARY.write_text(
        json.dumps(
            {
                "updated": _now(),
                "note": note,
                "windows": WINDOWS,
                "workers": WORKERS,
                "a_jun": A_JUN,
                "a_aug": A_AUG,
                "cost_floor": COST_FLOOR,
                "epoch": epoch,
                "history_tail": history[-20:],
                "n_history": len(history),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    history: list[dict] = []
    all_by: dict[str, dict[str, float]] = {}
    epoch = 0

    # Resume: load finished round JSON, autopsy, then gen (skip re-seed).
    resume = str(os.environ.get("BT_RESUME_FROM") or "").strip()
    queue: list[str] = []
    gen_i = 0
    if resume:
        rows = _load_round(resume)
        by = _table(rows)
        if by:
            all_by.update(by)
            loss = _loss_diag_round(resume, rows)
            history.append(
                {
                    "round": resume,
                    "rc": 0,
                    "elapsed_s": 0,
                    "n": len(by),
                    "passes": _pass_list(by),
                    "top": [
                        {"v": v, "eqs": eqs, "score": round(_score(eqs), 1)}
                        for v, eqs in sorted(by.items(), key=lambda kv: -_score(kv[1]))[
                            :5
                        ]
                    ],
                    "aug_fail_mode": loss.get("aug_fail_mode"),
                    "loss_diag": loss.get("path"),
                }
            )
            _write_status(
                f"# B inverse autonomy (resume)\n\n"
                f"updated: {_now()}\n\n"
                f"Loaded `{resume}` n={len(by)} aug_fail_mode=`{loss.get('aug_fail_mode')}`\n"
                f"diag: {loss.get('path')}\n"
            )
            if history[-1]["passes"]:
                star = history[-1]["passes"][0]
                _promote(star)
                subprocess.run([PY, str(LEDGER_REBUILD)], cwd=str(ROOT), check=False)
                _write_status(
                    f"# PASS on resume `{star}`\n\nupdated: {_now()}\n"
                )
                return
            # fall into gen loop with empty queue
        else:
            queue = list(SEED_ROUNDS)
    else:
        queue = list(SEED_ROUNDS)

    while True:
        if not queue:
            gen_i += 1
            if MAX_GEN > 0 and gen_i > MAX_GEN:
                break
            diag = _diagnose(all_by)
            # carry last round's aug fail mode into gen
            if history:
                diag["aug_fail_mode"] = str(
                    history[-1].get("aug_fail_mode") or "mixed"
                )
                # carry kick list so gen does not reinvent kicked skeletons
                kd = history[-1].get("kick") or []
                if kd:
                    diag["kick"] = ",".join(kd)
            rid, _vars = _gen_pack(gen_i, diag)
            queue.append(rid)
            _write_status(
                f"# B inverse autonomy (loop-until-PASS)\n\n"
                f"updated: {_now()}\n\n"
                f"## Gen epoch {gen_i} → `{rid}` ({len(_vars)} variants)\n"
                f"- diag: {diag}\n"
                f"- workers: {WORKERS}\n"
                f"- history rounds: {len(history)}\n"
                f"- rule: diagnose month losses first, then lift together\n"
            )

        rid = queue.pop(0)
        t0 = time.time()
        rc = _run_round(rid)
        rows = _load_round(rid)
        by = _table(rows)
        all_by.update(by)
        passes = _pass_list(by)
        history.append(
            {
                "round": rid,
                "rc": rc,
                "elapsed_s": round(time.time() - t0, 1),
                "n": len(by),
                "passes": passes,
                "top": sorted(by.items(), key=lambda kv: -_score(kv[1]))[:5],
            }
        )
        # JSON-serialize top without huge payload
        history[-1]["top"] = [
            {"v": v, "eqs": eqs, "score": round(_score(eqs), 1)}
            for v, eqs in sorted(by.items(), key=lambda kv: -_score(kv[1]))[:5]
        ]
        _save_summary(history, gen_i, f"after {rid}")

        # REQUIRED: month-loss autopsy before any next gen / conclusion
        loss = _loss_diag_round(rid, rows)
        history[-1]["aug_fail_mode"] = loss.get("aug_fail_mode")
        history[-1]["loss_diag"] = loss.get("path")
        history[-1]["kick"] = loss.get("kick") or []
        history[-1]["verdicts"] = loss.get("verdicts") or {}

        body = (
            f"# B inverse autonomy (loop-until-PASS)\n\n"
            f"updated: {_now()}\n\n"
            f"## Round `{rid}` done (rc={rc}, epoch_gen={gen_i})\n\n"
            f"```\n{_fmt(by)}\n```\n\n"
            f"**Loss autopsy**: `{loss.get('aug_fail_mode')}` → {loss.get('path')}\n"
            f"- KEEP: {loss.get('keep') or '—'}\n"
            f"- TUNE: {loss.get('tune') or '—'}\n"
            f"- EVOLVE: {loss.get('evolve') or '—'}\n"
            f"- KICK: {loss.get('kick') or '—'}\n\n"
            f"PASS: {passes or '(none)'}\n"
            f"queue_left: {queue or '(will gen next)'}\n"
        )
        if passes:
            star = passes[0]
            body += f"\n**FOUND `{star}` — promoting to ACTIVE_B_STARS**\n"
            _write_status(body)
            _promote(star)
            subprocess.run([PY, str(LEDGER_REBUILD)], cwd=str(ROOT), check=False)
            # also register pack SRC if dynamic
            body += f"\nLedger rebuilt. Autonomy **STOP** (PASS).\n"
            _write_status(body)
            _save_summary(history, gen_i, f"PASS {star}")
            return

        near = ""
        if all_by:
            near = max(all_by.items(), key=lambda kv: _score(kv[1]))[0]
        body += f"\nNo PASS — continue. Near-miss so far: `{near}`\n"
        _write_status(body)

    # max gen exhausted
    near = max(all_by.items(), key=lambda kv: _score(kv[1]))[0] if all_by else ""
    _write_status(
        f"# B inverse autonomy\n\n"
        f"updated: {_now()}\n\n"
        f"## Stopped: MAX_GEN={MAX_GEN} reached without PASS\n\n"
        f"Near-miss: `{near}`\n"
    )
    subprocess.run([PY, str(LEDGER_REBUILD)], cwd=str(ROOT), check=False)


if __name__ == "__main__":
    main()
