#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Walk-forward 选币：train 6m → test 3m，产出 allow/deny 并做 OOS 对比。

选币分数用固定本金期望（避免复利路径吹票）；OOS 同时报 fixed + compound。
模式:
  all          — 全宇宙打榜（基线）
  live25       — 现网缓存宇宙
  deny_skip    — 全宇宙打榜，开仓跳过 deny
  allow_rank   — 仅在 allow 宇宙内打榜 Top3
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_DIR = ROOT / "runs" / "bt_flows"
OUT_JSON = OUT_DIR / "wf_coin_screen_6m3m.json"
OUT_TXT = OUT_DIR / "wf_coin_screen_6m3m.txt"
ALLOW_JSON = ROOT / "runs" / "universe_wf_allow.json"
DENY_JSON = ROOT / "runs" / "universe_wf_deny.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
TRAIN_D = 180
TEST_D = 90

# train 选币门槛（固定仓位归因）
MIN_N = 5
ALLOW_MAX_SL = 0.40  # sl_rate < 40%
ALLOW_MIN_AVG_RET = 0.0
DENY_MIN_SL = 0.45  # sl_rate >= 45% 或 avg_ret < 0 且 n够


def all_universe() -> list[str]:
    p = ROOT / "runs" / "universe_all_usdt_swap.json"
    items = json.loads(p.read_text(encoding="utf-8")).get("instruments") or []
    return [x["instId"] for x in items]


def live_universe() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])[:40]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 80 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    return panel


def build_legs(panel: dict) -> list[dict]:
    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h} names={len(panel)}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def coin_stats(legs: list[dict], t0: int, t1: int) -> dict[str, dict]:
    """Fixed-size per-leg stats in [t0,t1). Cool not applied (per-coin quality)."""
    by: dict[str, dict] = {}
    margin = EQ0 * FRAC / N_WIN / 3  # assume full Top3 for comparable unit
    notional = margin * LEVER
    for x in legs:
        if not (t0 <= x["ts"] < t1):
            continue
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        pnl = notional * ret - notional * FEE * 2
        inst = x["inst"]
        row = by.get(inst)
        if row is None:
            row = {
                "inst": inst,
                "base": inst.split("-")[0],
                "n": 0,
                "n_win": 0,
                "n_sl": 0,
                "sum_ret": 0.0,
                "pnl": 0.0,
            }
            by[inst] = row
        row["n"] += 1
        row["sum_ret"] += ret
        row["pnl"] += pnl
        row["n_sl"] += int(reason == "sl")
        row["n_win"] += int(pnl > 0)
    for row in by.values():
        n = row["n"]
        row["avg_ret"] = row["sum_ret"] / n if n else 0.0
        row["sl_rate"] = row["n_sl"] / n if n else 0.0
        row["win_pct"] = row["n_win"] / n * 100 if n else 0.0
        row["pnl"] = round(row["pnl"], 2)
        del row["sum_ret"]
    return by


def pick_allow_deny(stats: dict[str, dict]) -> tuple[list[str], list[str], list[dict], list[dict]]:
    allow_rows = []
    deny_rows = []
    for inst, r in stats.items():
        if r["n"] < MIN_N:
            continue
        if r["avg_ret"] > ALLOW_MIN_AVG_RET and r["sl_rate"] < ALLOW_MAX_SL:
            allow_rows.append(r)
        if r["avg_ret"] < 0 or r["sl_rate"] >= DENY_MIN_SL:
            deny_rows.append(r)
    # allow 优先：avg_ret 高、sl 低
    allow_rows.sort(key=lambda x: (-x["avg_ret"], x["sl_rate"], -x["n"]))
    deny_rows.sort(key=lambda x: (x["avg_ret"], -x["sl_rate"], -x["n"]))
    allow = [r["inst"] for r in allow_rows]
    deny = [r["inst"] for r in deny_rows]
    # 若同币两边都进，以 deny 为准踢出 allow（更保守）
    deny_set = set(deny)
    allow = [i for i in allow if i not in deny_set]
    allow_rows = [r for r in allow_rows if r["inst"] not in deny_set]
    return allow, deny, allow_rows, deny_rows


def simulate(
    legs: list[dict],
    *,
    t0: int,
    t1: int,
    compound: bool,
    skip: set[str] | None = None,
) -> dict:
    skip = skip or set()
    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in skip]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    n_tr = n_sk = n_empty = 0
    blew = False
    names: set[str] = set()

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if not grp:
            n_empty += 1
            continue
        if compound and eq < 50:
            blew = True
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
            names.add(x["inst"])
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            n_sk += 1
            continue
        n_tr += 1
        base_eq = eq if compound else EQ0
        margin = base_eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
        if compound:
            eq += pnl
            peak = max(peak, eq)
            min_eq = min(min_eq, eq)
            max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
            if eq <= 0:
                blew = True
                eq = 0.0
                break
        else:
            eq += pnl
            peak = max(peak, eq)
            min_eq = min(min_eq, eq)
            max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)

    return {
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "n_tr": n_tr,
        "n_sk": n_sk,
        "n_legs": len(wlegs),
        "n_names": len(names),
        "blew": blew,
        "compound": compound,
    }


def fmt(r: dict) -> str:
    return (
        f"{'C' if r['compound'] else 'F'} "
        f"pnl={r['pnl']:+10.2f} end={r['equity_end']:10.2f} "
        f"DD={r['dd']:6.2f}% min={r['min_eq']:8.2f} "
        f"tr={r['n_tr']:3d} sk={r['n_sk']:3d} legs={r['n_legs']:4d} "
        f"names={r['n_names']:3d} blew={r['blew']}"
    )


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(BJ)
    t_end = now

    folds = []
    # fold0 最近：train [now-270d, now-90d) test [now-90d, now)
    # fold1：train [now-360d, now-180d) test [now-180d, now-90d)
    for i, test_end_off in enumerate([0, TEST_D]):
        test_end = t_end - timedelta(days=test_end_off)
        test_start = test_end - timedelta(days=TEST_D)
        train_end = test_start
        train_start = train_end - timedelta(days=TRAIN_D)
        folds.append(
            {
                "id": f"fold{i}",
                "label": f"train {train_start.date()}→{train_end.date()} | "
                f"test {test_start.date()}→{test_end.date()}",
                "train0": ms(train_start),
                "train1": ms(train_end),
                "test0": ms(test_start),
                "test1": ms(test_end),
                "train_start": train_start.strftime("%Y-%m-%d"),
                "train_end": train_end.strftime("%Y-%m-%d"),
                "test_start": test_start.strftime("%Y-%m-%d"),
                "test_end": test_end.strftime("%Y-%m-%d"),
            }
        )

    uni_all = all_universe()
    uni_live = live_universe()
    print(f"load panel all={len(uni_all)} live={len(uni_live)}", flush=True)
    panel_all = load_panel(uni_all)
    panel_live = {k: panel_all[k] for k in uni_live if k in panel_all}
    print(f"panel_all={len(panel_all)} panel_live={len(panel_live)}", flush=True)

    print("build legs ALL…", flush=True)
    legs_all = build_legs(panel_all)
    print(f"legs_all={len(legs_all)}", flush=True)
    print("build legs LIVE25…", flush=True)
    legs_live = build_legs(panel_live)
    print(f"legs_live={len(legs_live)}", flush=True)

    report_folds = []
    lines = [
        "Walk-forward 选币 6m train / 3m test",
        f"rules: BJ00+01 Top3→gate 5x SL10% cool≥40% seed={EQ0}",
        f"allow: n≥{MIN_N} avg_ret>0 sl_rate<{ALLOW_MAX_SL:.0%} (fixed unit)",
        f"deny:  n≥{MIN_N} and (avg_ret<0 or sl_rate≥{DENY_MIN_SL:.0%})",
        "OOS modes: all | live25 | deny_skip | allow_rank",
        "",
    ]

    latest_allow: list[str] = []
    latest_deny: list[str] = []
    latest_allow_rows: list[dict] = []
    latest_deny_rows: list[dict] = []

    for fi, fold in enumerate(folds):
        print(f"\n=== {fold['label']} ===", flush=True)
        stats = coin_stats(legs_all, fold["train0"], fold["train1"])
        allow, deny, allow_rows, deny_rows = pick_allow_deny(stats)
        print(f"train traded={len(stats)} allow={len(allow)} deny={len(deny)}", flush=True)

        if fi == 0:
            latest_allow = allow
            latest_deny = deny
            latest_allow_rows = allow_rows
            latest_deny_rows = deny_rows

        # allow_rank legs for this fold's allow set
        allow_panel = {k: panel_all[k] for k in allow if k in panel_all}
        if len(allow_panel) >= 12:
            print(f"build legs ALLOW n={len(allow_panel)}…", flush=True)
            legs_allow = build_legs(allow_panel)
        else:
            print(f"ALLOW too small ({len(allow_panel)}), skip allow_rank", flush=True)
            legs_allow = []

        modes = {}
        for compound in (False, True):
            tag = "compound" if compound else "fixed"
            modes[f"all_{tag}"] = simulate(
                legs_all, t0=fold["test0"], t1=fold["test1"], compound=compound
            )
            modes[f"live25_{tag}"] = simulate(
                legs_live, t0=fold["test0"], t1=fold["test1"], compound=compound
            )
            modes[f"deny_skip_{tag}"] = simulate(
                legs_all,
                t0=fold["test0"],
                t1=fold["test1"],
                compound=compound,
                skip=set(deny),
            )
            if legs_allow:
                modes[f"allow_rank_{tag}"] = simulate(
                    legs_allow, t0=fold["test0"], t1=fold["test1"], compound=compound
                )

        fold_out = {
            **{k: fold[k] for k in (
                "id", "label", "train_start", "train_end", "test_start", "test_end"
            )},
            "train_n_stats": len(stats),
            "allow_n": len(allow),
            "deny_n": len(deny),
            "allow": [x.split("-")[0] for x in allow],
            "deny": [x.split("-")[0] for x in deny],
            "allow_detail": [
                {
                    "base": r["base"],
                    "inst": r["inst"],
                    "n": r["n"],
                    "avg_ret_pct": round(r["avg_ret"] * 100, 3),
                    "sl_rate_pct": round(r["sl_rate"] * 100, 2),
                    "win_pct": round(r["win_pct"], 2),
                    "pnl_fixed_unit": r["pnl"],
                }
                for r in allow_rows
            ],
            "deny_detail": [
                {
                    "base": r["base"],
                    "inst": r["inst"],
                    "n": r["n"],
                    "avg_ret_pct": round(r["avg_ret"] * 100, 3),
                    "sl_rate_pct": round(r["sl_rate"] * 100, 2),
                    "win_pct": round(r["win_pct"], 2),
                    "pnl_fixed_unit": r["pnl"],
                }
                for r in deny_rows
            ],
            "oos": modes,
        }
        report_folds.append(fold_out)

        lines.append(f"=== {fold['label']} ===")
        lines.append(f"train names={len(stats)} allow={len(allow)} deny={len(deny)}")
        lines.append("ALLOW: " + (", ".join(fold_out["allow"]) or "(none)"))
        lines.append("DENY:  " + (", ".join(fold_out["deny"]) or "(none)"))
        lines.append("OOS:")
        for key in (
            "all_fixed",
            "live25_fixed",
            "deny_skip_fixed",
            "allow_rank_fixed",
            "all_compound",
            "live25_compound",
            "deny_skip_compound",
            "allow_rank_compound",
        ):
            if key in modes:
                lines.append(f"  {key:<22} {fmt(modes[key])}")
        lines.append("")

    # ---- live deny = union(folds) ∪ crisis-window deny ----
    crisis_start = datetime(2024, 6, 1, tzinfo=BJ)
    crisis_end = datetime(2024, 12, 1, tzinfo=BJ)
    crisis_stats = coin_stats(legs_all, ms(crisis_start), ms(crisis_end))
    _, crisis_deny, _, crisis_deny_rows = pick_allow_deny(crisis_stats)
    print(
        f"crisis deny window {crisis_start.date()}→{crisis_end.date()} "
        f"deny={len(crisis_deny)}",
        flush=True,
    )

    fold_denies: list[set[str]] = []
    fold_allows: list[set[str]] = []
    all_deny_rows: dict[str, dict] = {}
    for fo in report_folds:
        d_inst = []
        for x in fo["deny_detail"]:
            inst = x.get("inst") or f"{x['base']}-USDT-SWAP"
            d_inst.append(inst)
            row = dict(x)
            row["source"] = fo["id"]
            all_deny_rows[inst] = row
        fold_denies.append(set(d_inst))
        fold_allows.append({f"{b}-USDT-SWAP" for b in fo["allow"]})

    for r in crisis_deny_rows:
        all_deny_rows[r["inst"]] = {
            "base": r["base"],
            "n": r["n"],
            "avg_ret_pct": round(r["avg_ret"] * 100, 3),
            "sl_rate_pct": round(r["sl_rate"] * 100, 2),
            "win_pct": round(r["win_pct"], 2),
            "pnl_fixed_unit": r["pnl"],
            "source": "crisis_2024h2",
        }

    union_deny = set().union(*fold_denies) if fold_denies else set()
    union_deny |= set(crisis_deny)
    # stable = appear in >=2 sources (fold0, fold1, crisis)
    sources = fold_denies + [set(crisis_deny)]
    stable_deny = set()
    for inst in union_deny:
        hit = sum(1 for s in sources if inst in s)
        if hit >= 2:
            stable_deny.add(inst)

    # live uses UNION (broader skip); keep fold0 allow
    live_deny = sorted(union_deny)
    live_allow = [i for i in latest_allow if i not in union_deny]

    # OOS retest with union deny on fold0 test window
    union_oos = {}
    for compound in (False, True):
        tag = "compound" if compound else "fixed"
        union_oos[f"deny_union_{tag}"] = simulate(
            legs_all,
            t0=folds[0]["test0"],
            t1=folds[0]["test1"],
            compound=compound,
            skip=set(live_deny),
        )
        union_oos[f"deny_stable_{tag}"] = simulate(
            legs_all,
            t0=folds[0]["test0"],
            t1=folds[0]["test1"],
            compound=compound,
            skip=stable_deny,
        )

    allow_payload = {
        "generated": now.strftime("%Y-%m-%d %H:%M:%S%z"),
        "method": "walk_forward_6m_train_fixed_expectancy",
        "train": f"{folds[0]['train_start']}→{folds[0]['train_end']}",
        "test_oos": f"{folds[0]['test_start']}→{folds[0]['test_end']}",
        "criteria": {
            "min_n": MIN_N,
            "avg_ret_gt": ALLOW_MIN_AVG_RET,
            "sl_rate_lt": ALLOW_MAX_SL,
            "note": "fold0 allow minus union deny",
        },
        "n": len(live_allow),
        "instruments": live_allow,
        "bases": [x.split("-")[0] for x in live_allow],
        "detail": [
            {
                "base": r["base"],
                "inst": r["inst"],
                "n": r["n"],
                "avg_ret_pct": round(r["avg_ret"] * 100, 3),
                "sl_rate_pct": round(r["sl_rate"] * 100, 2),
                "win_pct": round(r["win_pct"], 2),
            }
            for r in latest_allow_rows
            if r["inst"] in set(live_allow)
        ],
        "how_to_use": {
            "prefer": "deny_skip: keep full ranking, skip deny legs at entry",
            "alt": "allow_rank: replace board universe with allow list (need ≥12 names)",
            "live_hook": "load runs/universe_wf_deny.json in live_board_crush skip filter",
        },
    }
    deny_payload = {
        "generated": allow_payload["generated"],
        "method": "wf_fold_union_plus_crisis_2024h2",
        "train_folds": [f"{f['train_start']}→{f['train_end']}" for f in folds],
        "crisis_train": f"{crisis_start.date()}→{crisis_end.date()}",
        "criteria": {
            "min_n": MIN_N,
            "avg_ret_lt_or_sl_ge": [0.0, DENY_MIN_SL],
            "combine": "union(fold0_deny, fold1_deny, crisis_deny)",
        },
        "n": len(live_deny),
        "instruments": live_deny,
        "bases": [x.split("-")[0] for x in live_deny],
        "stable_intersect_ge2": sorted(x.split("-")[0] for x in stable_deny),
        "fold0_only": sorted(x.split("-")[0] for x in latest_deny),
        "crisis_only": sorted(
            x.split("-")[0] for x in crisis_deny if x not in set(latest_deny)
        ),
        "detail": [
            {
                "base": (all_deny_rows.get(inst) or {}).get("base", inst.split("-")[0]),
                "inst": inst,
                **{
                    k: (all_deny_rows.get(inst) or {}).get(k)
                    for k in ("n", "avg_ret_pct", "sl_rate_pct", "win_pct", "source")
                    if (all_deny_rows.get(inst) or {}).get(k) is not None
                },
            }
            for inst in live_deny
        ],
        "oos_fold0_retest": union_oos,
    }

    latest_oos = report_folds[0]["oos"]
    verdict_bits = []
    base_pnl = latest_oos["all_fixed"]["pnl"]
    for name, r in [
        ("deny_fold0_fixed", latest_oos.get("deny_skip_fixed")),
        ("deny_union_fixed", union_oos.get("deny_union_fixed")),
        ("deny_stable_fixed", union_oos.get("deny_stable_fixed")),
        ("live25_fixed", latest_oos.get("live25_fixed")),
    ]:
        if not r:
            continue
        delta = r["pnl"] - base_pnl
        verdict_bits.append(
            f"{name}: pnl={r['pnl']:+.1f} (vs all {delta:+.1f}) DD={r['dd']:.1f}%"
        )

    lines += [
        "=== 再训练实盘 DENY（fold并集 ∪ 2024H2危机窗）===",
        f"fold0 deny({len(latest_deny)}): "
        + ", ".join(x.split("-")[0] for x in latest_deny),
        f"crisis deny({len(crisis_deny)}): "
        + ", ".join(x.split("-")[0] for x in crisis_deny),
        f"UNION live deny({len(live_deny)}): "
        + ", ".join(x.split("-")[0] for x in live_deny),
        f"stable(≥2 sources)({len(stable_deny)}): "
        + ", ".join(x.split("-")[0] for x in sorted(stable_deny)),
        "OOS fold0 retest: " + " | ".join(verdict_bits),
        f"  deny_union_compound: {fmt(union_oos['deny_union_compound'])}",
        f"  deny_stable_compound: {fmt(union_oos['deny_stable_compound'])}",
        "实盘写入 universe_wf_deny.json = UNION",
        "",
        f"wrote {ALLOW_JSON}",
        f"wrote {DENY_JSON}",
    ]

    report = {
        "seed": EQ0,
        "train_days": TRAIN_D,
        "test_days": TEST_D,
        "criteria": {
            "min_n": MIN_N,
            "allow_sl_lt": ALLOW_MAX_SL,
            "deny_sl_ge": DENY_MIN_SL,
        },
        "folds": report_folds,
        "crisis": {
            "start": str(crisis_start.date()),
            "end": str(crisis_end.date()),
            "deny": [x.split("-")[0] for x in crisis_deny],
        },
        "recommend": {
            "allow": allow_payload,
            "deny": deny_payload,
            "deny_mode": "union_folds_plus_crisis",
        },
        "oos_union": union_oos,
    }

    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ALLOW_JSON.write_text(json.dumps(allow_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    DENY_JSON.write_text(json.dumps(deny_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n".join(lines[-25:]), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
