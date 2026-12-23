# -*- coding: utf-8 -*-
"""h60 救到 vs 误杀 触发时刻形状（aave keep_trades + block 表标签）。

误杀 = 拦不如不拦。目标：找出能踢掉误杀、尽量留救到的 thr。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
BLOCK = FLOW / "F_probe_bj01_special_exits_block_vs_base.json"
OUT = FLOW / "F_diag_h60_shape_split_saved_vs_miskill.json"
HOUR, MIN = 3_600_000, 60_000


def load_bars(ib, inst: str, t0: int, t1: int) -> dict[int, tuple]:
    by: dict[int, tuple] = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def feats_at_fire(by, entry: float, em: int, fire_bar: int, n_bars: int = 30) -> dict:
    bars = []
    tt = (em // MIN) * MIN
    while tt <= fire_bar:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            bars.append((tt, *got))
        tt += MIN
    if len(bars) < n_bars:
        return {"ok": False, "n": len(bars)}
    peak = mae = 0.0
    for _, _o, h, l, c in bars:
        peak = max(peak, h / entry - 1.0)
        mae = max(mae, (entry - l) / entry)
    win = bars[-n_bars:]
    closes = [b[4] for b in win]
    highs = [b[2] for b in win]
    lows = [b[3] for b in win]
    rc = closes[-1] / entry - 1.0
    downs = sum(1 for i in range(1, n_bars) if closes[i] < closes[i - 1] - 1e-15)
    net = (closes[0] - closes[-1]) / closes[0]
    half = max(1, n_bars // 2)
    net_last = (closes[-half] - closes[-1]) / closes[-half]
    # depth: how deep close is vs mae
    depth = (-rc / mae) if mae > 1e-12 else 0.0
    # bounce in window: max close recovery from window low
    w_low = min(lows)
    bounce = (max(closes) - w_low) / entry if entry > 0 else 0.0
    # max single-bar bounce (close up)
    max_up = 0.0
    for i in range(1, n_bars):
        if closes[i] > closes[i - 1]:
            max_up = max(max_up, (closes[i] - closes[i - 1]) / entry)
    # grind: consecutive down closes
    grind = cur = 0
    for i in range(1, n_bars):
        if closes[i] < closes[i - 1] - 1e-15:
            cur += 1
            grind = max(grind, cur)
        else:
            cur = 0
    # hold minutes
    hold_m = (fire_bar + 59_999 - em) / 60_000.0
    # first 15m net / last 15m of the 30
    net_first15 = (closes[0] - closes[14]) / closes[0] if len(closes) >= 15 else None
    # gap mae - |rc| (shallow close vs deep wick)
    mae_gap = mae + rc  # mae - (-rc)
    # touch distance: max high in window vs entry
    hi_gap = max((h / entry - 1.0) for h in highs)
    # red frac of 30
    red_n = sum(1 for c in closes if c < entry - 1e-15)
    return {
        "ok": True,
        "hold_m": round(hold_m, 2),
        "peak": round(peak, 5),
        "mae": round(mae, 5),
        "rc": round(rc, 5),
        "depth": round(depth, 4),
        "downs": downs,
        "net": round(net, 5),
        "net_last": round(net_last, 5),
        "net_first15": round(net_first15, 5) if net_first15 is not None else None,
        "bounce": round(bounce, 5),
        "max_up": round(max_up, 5),
        "grind": grind,
        "mae_gap": round(mae_gap, 5),
        "hi_gap": round(hi_gap, 5),
        "red_n": red_n,
        "n_bars": len(bars),
    }


def main() -> None:
    block = json.loads(BLOCK.read_text(encoding="utf-8"))["by_exit"]["h60"]
    # key by lab+sym+entry approx
    tag_by = {(r["lab"], r["sym"]): r for r in block["rows"]}

    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows_out = []
    for lab in [
        "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
        "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
        "jul26", "aug26", "sep26",
    ]:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            if str(t.get("reason")) != "ct_shape":
                continue
            sym = str(t["inst"]).split("-")[0]
            meta = tag_by.get((lab, sym))
            if not meta:
                continue
            em = int(t["entry_ts"])
            exit_ts = int(t["exit_ts"])
            fire_bar = (exit_ts // MIN) * MIN
            entry = float(t["entry_px"])
            by = load_bars(ib, str(t["inst"]), em, fire_bar + HOUR)
            f = feats_at_fire(by, entry, em, fire_bar)
            row = {
                "lab": lab,
                "sym": sym,
                "tag": meta["tag"],
                "delta": meta["delta"],
                "block_pnl": meta["block_pnl"],
                "noblock_pnl": meta["noblock_pnl"],
                "noblock_reason": meta["noblock_reason"],
                "entry_bj": t.get("entry_bj"),
                "exit_bj": t.get("exit_bj"),
                **f,
            }
            rows_out.append(row)
            print(
                f"{meta['tag']:7} {lab} {sym:8} Δ={meta['delta']:+7.1f} "
                f"hold={f.get('hold_m')} mae={f.get('mae')} rc={f.get('rc')} "
                f"depth={f.get('depth')} downs={f.get('downs')} netL={f.get('net_last')} "
                f"bounce={f.get('bounce')} grind={f.get('grind')} mae_gap={f.get('mae_gap')}",
                flush=True,
            )

    saved = [r for r in rows_out if r["tag"] == "saved"]
    mis = [r for r in rows_out if r["tag"] == "miskill"]

    def summ(xs: list, key: str):
        vs = [float(x[key]) for x in xs if x.get("ok") and x.get(key) is not None]
        if not vs:
            return None
        vs = sorted(vs)
        return {
            "n": len(vs),
            "min": round(vs[0], 5),
            "p25": round(vs[len(vs) // 4], 5),
            "p50": round(vs[len(vs) // 2], 5),
            "p75": round(vs[(3 * len(vs)) // 4], 5),
            "max": round(vs[-1], 5),
            "mean": round(sum(vs) / len(vs), 5),
        }

    keys = [
        "hold_m", "peak", "mae", "rc", "depth", "downs", "net", "net_last",
        "net_first15", "bounce", "max_up", "grind", "mae_gap", "hi_gap", "red_n",
    ]
    split = {
        "saved": {k: summ(saved, k) for k in keys},
        "miskill": {k: summ(mis, k) for k in keys},
    }

    # simple thr probes: keep if feat meets thr; score saved kept / mis killed
    probes = []

    def score(pred):
        ks = sum(1 for r in saved if r.get("ok") and pred(r))
        km = sum(1 for r in mis if r.get("ok") and pred(r))
        # want kill all mis, keep all saved
        return {
            "keep_saved": ks,
            "keep_miskill": km,
            "kill_miskill": len(mis) - km,
            "kill_saved": len(saved) - ks,
            "ok_strict": km == 0 and ks == len(saved),
        }

    cands = [
        ("mae>=0.04", lambda r: float(r["mae"]) >= 0.04),
        ("mae>=0.045", lambda r: float(r["mae"]) >= 0.045),
        ("mae>=0.05", lambda r: float(r["mae"]) >= 0.05),
        ("rc<=-0.04", lambda r: float(r["rc"]) <= -0.04),
        ("rc<=-0.045", lambda r: float(r["rc"]) <= -0.045),
        ("rc<=-0.05", lambda r: float(r["rc"]) <= -0.05),
        ("depth>=0.90", lambda r: float(r["depth"]) >= 0.90),
        ("depth>=0.92", lambda r: float(r["depth"]) >= 0.92),
        ("depth>=0.95", lambda r: float(r["depth"]) >= 0.95),
        ("net_last>=0.025", lambda r: float(r["net_last"]) >= 0.025),
        ("net_last>=0.03", lambda r: float(r["net_last"]) >= 0.03),
        ("downs>=17", lambda r: int(r["downs"]) >= 17),
        ("downs>=18", lambda r: int(r["downs"]) >= 18),
        ("grind>=6", lambda r: int(r["grind"]) >= 6),
        ("grind>=7", lambda r: int(r["grind"]) >= 7),
        ("bounce<=0.01", lambda r: float(r["bounce"]) <= 0.01),
        ("bounce<=0.015", lambda r: float(r["bounce"]) <= 0.015),
        ("mae_gap<=0.01", lambda r: float(r["mae_gap"]) <= 0.01),
        ("mae_gap<=0.005", lambda r: float(r["mae_gap"]) <= 0.005),
        ("hold_m<=45", lambda r: float(r["hold_m"]) <= 45),
        ("hold_m<=50", lambda r: float(r["hold_m"]) <= 50),
        ("mae>=0.04 & rc<=-0.04", lambda r: float(r["mae"]) >= 0.04 and float(r["rc"]) <= -0.04),
        ("mae>=0.04 & depth>=0.90", lambda r: float(r["mae"]) >= 0.04 and float(r["depth"]) >= 0.90),
        ("rc<=-0.04 & depth>=0.90", lambda r: float(r["rc"]) <= -0.04 and float(r["depth"]) >= 0.90),
        ("mae>=0.045 & depth>=0.92", lambda r: float(r["mae"]) >= 0.045 and float(r["depth"]) >= 0.92),
        ("mae>=0.04 & net_last>=0.025", lambda r: float(r["mae"]) >= 0.04 and float(r["net_last"]) >= 0.025),
        ("depth>=0.92 & bounce<=0.015", lambda r: float(r["depth"]) >= 0.92 and float(r["bounce"]) <= 0.015),
        ("mae>=0.04 & depth>=0.90 & bounce<=0.02", lambda r: float(r["mae"]) >= 0.04 and float(r["depth"]) >= 0.90 and float(r["bounce"]) <= 0.02),
        ("mae>=0.045 & rc<=-0.04 & depth>=0.90", lambda r: float(r["mae"]) >= 0.045 and float(r["rc"]) <= -0.04 and float(r["depth"]) >= 0.90),
    ]
    for name, pred in cands:
        sc = score(pred)
        # pnl if keep only these
        keep = [r for r in rows_out if r.get("ok") and pred(r)]
        dsum = sum(float(r["delta"]) for r in keep)
        sc["n_keep"] = len(keep)
        sc["sum_delta_keep"] = round(dsum, 2)
        sc["name"] = name
        probes.append(sc)
        print(
            f"PROBE {name:40} keepS={sc['keep_saved']}/{len(saved)} "
            f"keepM={sc['keep_miskill']}/{len(mis)} Δkeep={sc['sum_delta_keep']:+.1f} "
            f"strict={sc['ok_strict']}",
            flush=True,
        )

    # best: kill all miskill, max keep saved, then max sum_delta
    zero_mis = [p for p in probes if p["keep_miskill"] == 0]
    zero_mis.sort(key=lambda p: (-p["keep_saved"], -p["sum_delta_keep"]))
    best = zero_mis[:10]

    payload = {
        "note": (
            "h60 触发形状：救到 vs 误杀（误杀=拦不如不拦）。"
            "源 aave keep_trades + block_vs_base。"
        ),
        "n_saved": len(saved),
        "n_miskill": len(mis),
        "sum_delta_saved": round(sum(r["delta"] for r in saved), 2),
        "sum_delta_miskill": round(sum(r["delta"] for r in mis), 2),
        "split": split,
        "rows": rows_out,
        "probes": probes,
        "best_zero_miskill": best,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("--- best zero-miskill ---", flush=True)
    for p in best:
        print(p, flush=True)
    print(f"-> {OUT.name}", flush=True)


if __name__ == "__main__":
    main()
