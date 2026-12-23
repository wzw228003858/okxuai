#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网宇宙亏损单共性 + 可避免性过滤测试。"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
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
OUT = ROOT / "runs" / "bt_flows" / "live_loss_commonality.json"
TXT = ROOT / "runs" / "bt_flows" / "live_loss_commonality.txt"
FILLS_DUMP = Path(
    r"C:\Users\Administrator\.cursor\projects\d-okxuai\agent-tools\b87ccf8b-2c2a-4cfd-a96d-299d6371463b.txt"
)

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200


def live_uni() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])[:40]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
    return panel


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def enrich(legs: list[dict]) -> list[dict]:
    hist = defaultdict(lambda: {"n": 0, "sl": 0})
    out = []
    for x in sorted(legs, key=lambda z: (z["ts"], z["inst"])):
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        bounce = float(x["h"]) / float(x["o"]) - 1.0 if x["o"] else 0.0
        range_pct = (float(x["h"]) - float(x["l"])) / float(x["o"]) if x["o"] else 0.0
        h = hist[x["inst"]]
        past_sl = (h["sl"] / h["n"]) if h["n"] >= 3 else None
        abs_rank = abs(float(x.get("rank_ret") or 0))
        row = {
            **x,
            "ret": ret,
            "exit": reason,
            "is_sl": reason == "sl",
            "is_loss": ret < 0,
            "abs_rank": abs_rank,
            "bounce": bounce,
            "range_pct": range_pct,
            "past_n": h["n"],
            "past_sl_rate": past_sl,
            "vol_m": float(x.get("vol") or 0) / 1e6,
            "disp": float(x.get("dispersion") or 0),
        }
        out.append(row)
        h["n"] += 1
        h["sl"] += int(reason == "sl")
    return out


def bucket(v: float, edges: list[float], labels: list[str]) -> str:
    for e, lab in zip(edges, labels):
        if v < e:
            return lab
    return labels[-1]


def summarize(rows: list[dict], label: str) -> dict:
    if not rows:
        return {"label": label, "n": 0}
    n = len(rows)
    sl_n = sum(1 for r in rows if r["is_sl"])
    by_inst = Counter(r["inst"].split("-")[0] for r in rows)
    by_hour = Counter(int(r.get("bj_hour") or 0) for r in rows)
    abs_b = Counter(
        bucket(r["abs_rank"], [0.05, 0.08, 0.12, 0.20, 0.30], ["<5%", "5-8%", "8-12%", "12-20%", "20-30%", "≥30%"])
        for r in rows
    )
    vol_b = Counter(
        bucket(r["vol_m"], [20, 50, 100, 200, 500], ["20-50M", "50-100M", "100-200M", "200-500M", "≥500M", "≥500M"])
        for r in rows
    )
    # fix vol buckets - gate already >=20M
    vol_b = Counter()
    for r in rows:
        v = r["vol_m"]
        if v < 30:
            vol_b["20-30M"] += 1
        elif v < 50:
            vol_b["30-50M"] += 1
        elif v < 100:
            vol_b["50-100M"] += 1
        elif v < 200:
            vol_b["100-200M"] += 1
        else:
            vol_b["≥200M"] += 1
    bounce_b = Counter(
        bucket(r["bounce"], [0.05, 0.10, 0.15, 0.25], ["<5%", "5-10%", "10-15%", "15-25%", "≥25%"])
        for r in rows
    )
    past_sl_b = Counter()
    for r in rows:
        p = r["past_sl_rate"]
        if p is None:
            past_sl_b["<3hist"] += 1
        elif p < 0.3:
            past_sl_b["<30%"] += 1
        elif p < 0.5:
            past_sl_b["30-50%"] += 1
        else:
            past_sl_b["≥50%"] += 1

    return {
        "label": label,
        "n": n,
        "sl_n": sl_n,
        "sl_rate": round(100 * sl_n / n, 1),
        "avg_ret": round(sum(r["ret"] for r in rows) / n, 4),
        "avg_abs_rank": round(sum(r["abs_rank"] for r in rows) / n, 4),
        "avg_vol_m": round(sum(r["vol_m"] for r in rows) / n, 1),
        "avg_bounce": round(sum(r["bounce"] for r in rows) / n, 4),
        "avg_disp": round(sum(r["disp"] for r in rows) / n, 4),
        "avg_range": round(sum(r["range_pct"] for r in rows) / n, 4),
        "top_inst": by_inst.most_common(12),
        "by_hour": dict(sorted(by_hour.items())),
        "abs_rank_bucket": dict(abs_b.most_common()),
        "vol_bucket": dict(vol_b.most_common()),
        "bounce_bucket": dict(bounce_b.most_common()),
        "past_sl_bucket": dict(past_sl_b.most_common()),
    }


def simulate(legs: list[dict], *, cool: bool = True, days: int | None = None) -> dict:
    if days:
        all_days = sorted({x["day"] for x in legs})
        keep = set(all_days[-days:])
        legs = [x for x in legs if x["day"] in keep]
    by_ts: dict[int, list] = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    recent: list[float] = []
    n_tr = n_sk = n_sl_legs = 0
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50:
            break
        rets = []
        n_sl = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
            n_sl_legs += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if cool and past5 is not None and past5 >= COOL:
            n_sk += 1
            continue
        budget = eq * FRAC / N_WIN
        margin = budget / len(grp)
        pnl = 0.0
        for ret in rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
        eq += pnl
        n_tr += 1
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if eq <= 0:
            eq = 0.0
            break
    return {
        "end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "min": round(min_eq, 2),
        "tr": n_tr,
        "skip": n_sk,
        "legs": len(legs),
        "sl_legs": n_sl_legs,
    }


def filter_legs(rows: list[dict], pred) -> list[dict]:
    keys = ("ts", "day", "bj_hour", "inst", "o", "h", "l", "c", "rank_ret", "vol", "dispersion", "side")
    return [{k: r[k] for k in keys if k in r} for r in rows if pred(r)]


def parse_live_fills(path: Path) -> dict:
    if not path.exists():
        return {"n": 0, "losses": []}
    raw = path.read_text(encoding="utf-8", errors="replace")
    j = json.loads(raw)
    fills = (((j.get("data") or {}).get("data")) or [])
    # board crush clOrdId prefix bc...
    # also aggregate by inst fillPnl
    by_inst = defaultdict(lambda: {"pnl": 0.0, "fee": 0.0, "n": 0, "bc_n": 0})
    losses = []
    for f in fills:
        inst = str(f.get("instId") or "")
        try:
            pnl = float(f.get("fillPnl") or 0)
            fee = float(f.get("fee") or 0)
        except Exception:
            continue
        cid = str(f.get("clOrdId") or "")
        is_bc = cid.startswith("bc")
        by_inst[inst]["pnl"] += pnl
        by_inst[inst]["fee"] += fee
        by_inst[inst]["n"] += 1
        by_inst[inst]["bc_n"] += int(is_bc)
        if pnl < -0.01:
            ts = int(f.get("fillTime") or f.get("ts") or 0)
            dt = datetime.fromtimestamp(ts / 1000, tz=BJ).isoformat(timespec="seconds") if ts else ""
            losses.append(
                {
                    "inst": inst,
                    "pnl": round(pnl, 4),
                    "fee": round(fee, 4),
                    "side": f.get("side"),
                    "posSide": f.get("posSide"),
                    "px": f.get("fillPx"),
                    "sz": f.get("fillSz"),
                    "clOrdId": cid,
                    "is_board_crush": is_bc,
                    "ts_bj": dt,
                }
            )
    losses.sort(key=lambda x: x["pnl"])
    inst_rows = [
        {"inst": k, **{kk: round(vv, 4) if isinstance(vv, float) else vv for kk, vv in v.items()}}
        for k, v in sorted(by_inst.items(), key=lambda kv: kv[1]["pnl"])
    ]
    return {
        "n_fills": len(fills),
        "n_loss_fills": len(losses),
        "loss_fills_top": losses[:30],
        "by_inst_pnl": inst_rows[:20],
        "bc_loss_fills": [x for x in losses if x["is_board_crush"]][:30],
    }


def main() -> int:
    print("parse live fills…", flush=True)
    live_fills = parse_live_fills(FILLS_DUMP)

    uni = live_uni()
    print(f"live universe={len(uni)}", flush=True)
    panel = load_panel(uni)
    legs = build_legs(panel)
    rows = enrich(legs)
    print(f"legs={len(rows)} panel={len(panel)}", flush=True)

    losses = [r for r in rows if r["is_loss"]]
    wins = [r for r in rows if not r["is_loss"]]
    sls = [r for r in rows if r["is_sl"]]

    # recent 90d focus
    days = sorted({r["day"] for r in rows})
    keep90 = set(days[-90:]) if days else set()
    losses90 = [r for r in losses if r["day"] in keep90]
    wins90 = [r for r in wins if r["day"] in keep90]

    loss_sum = summarize(losses, "all_losses")
    win_sum = summarize(wins, "all_wins")
    sl_sum = summarize(sls, "all_sl")
    loss90 = summarize(losses90, "loss_90d")
    win90 = summarize(wins90, "win_90d")

    # contrast features
    def avg(xs, key):
        return sum(float(x[key]) for x in xs) / len(xs) if xs else 0.0

    contrast = {
        "loss_vs_win": {
            "n_loss": len(losses),
            "n_win": len(wins),
            "abs_rank": [round(avg(losses, "abs_rank"), 4), round(avg(wins, "abs_rank"), 4)],
            "vol_m": [round(avg(losses, "vol_m"), 1), round(avg(wins, "vol_m"), 1)],
            "bounce": [round(avg(losses, "bounce"), 4), round(avg(wins, "bounce"), 4)],
            "disp": [round(avg(losses, "disp"), 4), round(avg(wins, "disp"), 4)],
            "range": [round(avg(losses, "range_pct"), 4), round(avg(wins, "range_pct"), 4)],
            "sl_share_of_losses": round(100 * sum(1 for r in losses if r["is_sl"]) / len(losses), 1) if losses else 0,
        },
        "loss90_vs_win90": {
            "n_loss": len(losses90),
            "n_win": len(wins90),
            "abs_rank": [round(avg(losses90, "abs_rank"), 4), round(avg(wins90, "abs_rank"), 4)],
            "vol_m": [round(avg(losses90, "vol_m"), 1), round(avg(wins90, "vol_m"), 1)],
            "bounce": [round(avg(losses90, "bounce"), 4), round(avg(wins90, "bounce"), 4)],
            "disp": [round(avg(losses90, "disp"), 4), round(avg(wins90, "disp"), 4)],
        },
    }

    # filter tests (cool ON, compound)
    candidates = [
        ("baseline", lambda r: True),
        ("kick_past_sl>=40%_n>=3", lambda r: not (r["past_sl_rate"] is not None and r["past_sl_rate"] >= 0.40)),
        ("kick_past_sl>=50%_n>=4", lambda r: not (r["past_sl_rate"] is not None and r["past_sl_rate"] >= 0.50 and r["past_n"] >= 4)),
        ("min_vol>=30M", lambda r: r["vol_m"] >= 30),
        ("min_vol>=50M", lambda r: r["vol_m"] >= 50),
        ("min_vol>=80M", lambda r: r["vol_m"] >= 80),
        ("abs_rank>=8%", lambda r: r["abs_rank"] >= 0.08),
        ("abs_rank>=10%", lambda r: r["abs_rank"] >= 0.10),
        ("abs_rank<=20%", lambda r: r["abs_rank"] <= 0.20),
        ("kick_abs_rank>=20%", lambda r: r["abs_rank"] < 0.20),
        ("kick_bounce_path_proxy_disp>=35%", lambda r: r["disp"] < 0.35),
        ("kick_ESP", lambda r: r["inst"] != "ESP-USDT-SWAP"),
        ("kick_ESP_H", lambda r: r["inst"] not in ("ESP-USDT-SWAP", "H-USDT-SWAP")),
        ("kick_lowliq_ESP_vol<30M", lambda r: not (r["inst"] == "ESP-USDT-SWAP" and r["vol_m"] < 30)),
        ("vol>=30M & past_sl<50%", lambda r: r["vol_m"] >= 30 and not (r["past_sl_rate"] is not None and r["past_sl_rate"] >= 0.50)),
        ("vol>=50M & abs_rank>=8%", lambda r: r["vol_m"] >= 50 and r["abs_rank"] >= 0.08),
        ("vol>=30M & kick_abs>=25%", lambda r: r["vol_m"] >= 30 and r["abs_rank"] < 0.25),
        ("blacklist_top_sl_names", None),  # filled below
    ]

    # dynamic blacklist: insts with sl_rate>=40% and n>=8
    inst_stats = defaultdict(lambda: {"n": 0, "sl": 0, "loss": 0})
    for r in rows:
        s = inst_stats[r["inst"]]
        s["n"] += 1
        s["sl"] += int(r["is_sl"])
        s["loss"] += int(r["is_loss"])
    bad_names = {
        k
        for k, v in inst_stats.items()
        if v["n"] >= 8 and (v["sl"] / v["n"]) >= 0.40
    }
    candidates[-1] = (
        f"blacklist_sl>=40%_n>=8 ({len(bad_names)})",
        lambda r, bad=bad_names: r["inst"] not in bad,
    )

    filter_results = []
    for name, pred in candidates:
        kept_rows = [r for r in rows if pred(r)]
        dropped = [r for r in rows if not pred(r)]
        drop_sl = sum(1 for r in dropped if r["is_sl"])
        legs_f = filter_legs(kept_rows, lambda r: True)
        res = {
            "name": name,
            "kept": len(kept_rows),
            "dropped": len(dropped),
            "drop_sl": drop_sl,
            "drop_sl_precision": round(100 * drop_sl / len(dropped), 1) if dropped else 0,
            "1m": simulate(legs_f, days=30),
            "3m": simulate(legs_f, days=90),
            "6m": simulate(legs_f, days=180),
            "12m": simulate(legs_f, days=365),
        }
        filter_results.append(res)
        print(
            f"{name}: kept={res['kept']} drop={res['dropped']} "
            f"12m={res['12m']['pnl']:+.0f} 3m={res['3m']['pnl']:+.0f}",
            flush=True,
        )

    # rank filters by 12m then 3m min_eq
    ranked = sorted(
        filter_results,
        key=lambda z: (z["12m"]["pnl"], z["3m"]["pnl"], z["12m"]["min"]),
        reverse=True,
    )

    # worst loss legs sample
    worst = sorted(losses, key=lambda r: r["ret"])[:25]
    worst_out = [
        {
            "day": r["day"],
            "h": r.get("bj_hour"),
            "inst": r["inst"].split("-")[0],
            "ret": round(r["ret"], 4),
            "exit": r["exit"],
            "abs_rank": round(r["abs_rank"], 4),
            "vol_m": round(r["vol_m"], 1),
            "bounce": round(r["bounce"], 4),
            "disp": round(r["disp"], 4),
            "past_sl": None if r["past_sl_rate"] is None else round(r["past_sl_rate"], 3),
        }
        for r in worst
    ]

    bad_name_detail = [
        {
            "inst": k.split("-")[0],
            "n": v["n"],
            "sl_rate": round(100 * v["sl"] / v["n"], 1),
            "loss_rate": round(100 * v["loss"] / v["n"], 1),
        }
        for k, v in sorted(inst_stats.items(), key=lambda kv: -(kv[1]["sl"] / kv[1]["n"] if kv[1]["n"] else 0))
        if v["n"] >= 5
    ]

    report = {
        "live_fills": live_fills,
        "universe_n": len(uni),
        "panel_n": len(panel),
        "n_legs": len(rows),
        "contrast": contrast,
        "loss_summary": loss_sum,
        "win_summary": win_sum,
        "sl_summary": sl_sum,
        "loss90": loss90,
        "win90": win90,
        "bad_names_sl40": [x.split("-")[0] for x in sorted(bad_names)],
        "inst_stats_ge5": bad_name_detail[:20],
        "worst_legs": worst_out,
        "filters": filter_results,
        "filters_ranked_12m": [
            {"name": x["name"], "12m": x["12m"], "3m": x["3m"], "drop_sl_precision": x["drop_sl_precision"]}
            for x in ranked[:8]
        ],
    }

    lines = [
        "现网宇宙亏损单共性 & 可避免性",
        f"universe={len(uni)} panel={len(panel)} legs={len(rows)} cool≥40% 5x SL10%",
        "",
        "===== 实盘成交亏损（账户 fills，近约3个月）=====",
        f"fills={live_fills.get('n_fills')} loss_fills={live_fills.get('n_loss_fills')}",
        "by_inst pnl (worst):",
    ]
    for row in (live_fills.get("by_inst_pnl") or [])[:12]:
        lines.append(
            f"  {row['inst']}: pnl={row['pnl']:+.2f} fee={row['fee']:.2f} "
            f"n={row['n']} bc_n={row['bc_n']}"
        )
    lines.append("board_crush loss fills:")
    for row in (live_fills.get("bc_loss_fills") or [])[:15]:
        lines.append(
            f"  {row['ts_bj']} {row['inst']} pnl={row['pnl']:+.2f} "
            f"{row['side']}/{row['posSide']} px={row['px']} cid={row['clOrdId']}"
        )

    lines += [
        "",
        "===== BT 亏损 vs 盈利共性（现网25宇宙）=====",
        f"loss n={contrast['loss_vs_win']['n_loss']} win n={contrast['loss_vs_win']['n_win']}",
        f"SL占亏损: {contrast['loss_vs_win']['sl_share_of_losses']}%",
        f"abs_rank loss/win: {contrast['loss_vs_win']['abs_rank']}",
        f"vol_m   loss/win: {contrast['loss_vs_win']['vol_m']}",
        f"bounce  loss/win: {contrast['loss_vs_win']['bounce']}",
        f"disp    loss/win: {contrast['loss_vs_win']['disp']}",
        f"range   loss/win: {contrast['loss_vs_win']['range']}",
        "",
        "亏损单币种 Top:",
        "  " + ", ".join(f"{a}:{b}" for a, b in loss_sum.get("top_inst") or []),
        "亏损 abs_rank 分布: " + str(loss_sum.get("abs_rank_bucket")),
        "亏损 vol 分布: " + str(loss_sum.get("vol_bucket")),
        "亏损 bounce 分布: " + str(loss_sum.get("bounce_bucket")),
        "亏损 past_sl 分布: " + str(loss_sum.get("past_sl_bucket")),
        "",
        f"高SL黑名单(≥40% & n≥8): {', '.join(report['bad_names_sl40']) or '(无)'}",
        "",
        "===== 过滤回测（cool ON，复利）=====",
    ]
    base = next(x for x in filter_results if x["name"] == "baseline")
    lines.append(
        f"baseline 12m pnl={base['12m']['pnl']:+.1f} DD={base['12m']['dd']}% "
        f"min={base['12m']['min']} | 3m={base['3m']['pnl']:+.1f}"
    )
    for x in ranked[:10]:
        lines.append(
            f"{x['name']}: kept={x['kept']} drop={x['dropped']} "
            f"drop中SL={x['drop_sl_precision']}% | "
            f"12m={x['12m']['pnl']:+.1f}(dd{x['12m']['dd']}/min{x['12m']['min']}) "
            f"3m={x['3m']['pnl']:+.1f} 1m={x['1m']['pnl']:+.1f}"
        )

    lines += ["", "===== 最差亏损腿样本 ====="]
    for r in worst_out[:15]:
        lines.append(
            f"{r['day']} H{r['h']} {r['inst']:8s} ret={r['ret']:+.3f} {r['exit']} "
            f"rank={r['abs_rank']:.3f} vol={r['vol_m']:.0f}M bounce={r['bounce']:.3f} "
            f"pastSL={r['past_sl']}"
        )

    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
