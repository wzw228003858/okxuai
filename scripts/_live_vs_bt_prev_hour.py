#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare live vs BT for the previous closed BJ hour only.

Cheap path: tip-refresh 1H for USDT-SWAP (or use local panel), build BT open24
board + gated TopN for that hour; diff vs live hour_snap / latest freeze.

Usage:
  python scripts/_live_vs_bt_prev_hour.py
  BT_HOUR=2026-09-12T20 python scripts/_live_vs_bt_prev_hour.py
  BT_SKIP_TIP=1  # local candles only
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=False)
for p in sorted((ROOT / "accounts").glob("*.env")):
    if p.stem.startswith("_") or p.stem == "default":
        continue
    load_dotenv(p, override=True)
    break

import retest_F_live_now as bt  # noqa: E402
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402
from okxuai.live_board_regime import passes_board_displace, raw_board_top_n  # noqa: E402
from okxuai.paths import app_root  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
OUT = ROOT / "runs" / "bt_flows" / "live_vs_bt_prev_hour.json"


def _hour_key_ts(hour_key: str) -> int:
    # 2026-09-12T20 → ms at BJ hour open
    dt = datetime.strptime(hour_key, "%Y-%m-%dT%H").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def _prev_hour_key(now: datetime | None = None) -> str:
    now = now or datetime.now(BJ)
    prev = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    return prev.strftime("%Y-%m-%dT%H")


def _load_recommend() -> dict:
    p = ROOT / "runs" / "recommend_F_sl10.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _gates(rec: dict) -> dict:
    g = dict(rec.get("gates") or {})
    return {
        "min_disp": float(g.get("min_disp") or 0.08),
        "min_vol": float(g.get("min_vol") or 20e6),
        "min_abs_ret": float(g.get("min_abs_ret") or 0.05),
        "max_abs_ret": float(g.get("max_abs_ret") or 0.30),
        "top_n": int(rec.get("top_n") or (rec.get("live_cfg") or {}).get("top_n") or 5),
        "min_list_age_days": float(rec.get("min_list_age_days") or 30),
        "deny_enabled": bool(rec.get("deny_skip_enabled", True)),
        "displace": bool(
            (g.get("board_displace_filter") if "board_displace_filter" in g else True)
        ),
    }


def _load_deny(rec: dict) -> set[str]:
    if not rec.get("deny_skip_enabled", True):
        return set()
    name = str(rec.get("deny_file") or "deny_useless_like.json")
    for base in (ROOT / "runs", app_root() / "runs", ROOT):
        p = base / name
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return {str(x) for x in raw}
            if isinstance(raw, dict):
                items = raw.get("insts") or raw.get("deny") or raw.get("names") or []
                return {str(x) for x in items}
    try:
        return set(bt.load_deny() or [])
    except Exception:
        return set()


def _find_live_snap(hour_key: str) -> tuple[str, dict] | None:
    accounts = ROOT / "runs" / "accounts"
    if not accounts.is_dir():
        return None
    safe = hour_key.replace(":", "").replace("/", "-")
    for d in sorted(accounts.iterdir()):
        if not d.is_dir():
            continue
        snap = d / "hour_snaps" / f"{safe}.json"
        if snap.exists():
            return d.name, json.loads(snap.read_text(encoding="utf-8"))
        latest = d / "live_board_crush_latest.json"
        if latest.exists():
            raw = json.loads(latest.read_text(encoding="utf-8"))
            bf = raw.get("board_freeze") or {}
            if str(bf.get("hour_key") or "") == hour_key:
                return d.name, {
                    "hour_key": hour_key,
                    "ts_bj": raw.get("ts_bj"),
                    "equity": raw.get("equity"),
                    "action": raw.get("action"),
                    "reason": raw.get("reason"),
                    "board_freeze": bf,
                    "open_legs": raw.get("open_legs")
                    if isinstance(raw.get("open_legs"), list)
                    else [],
                    "session": raw.get("session"),
                }
    return None


def _tip_1h_universe(*, tip_limit: int = 40, workers: int = 12) -> dict[str, int]:
    """Tip-refresh 1H only (no full history). Returns {inst: n_bars}."""
    cdir = ROOT / "data" / "candles"
    insts: list[str] = []
    if cdir.is_dir():
        for p in cdir.glob("*_USDT_SWAP_1H.json"):
            stem = p.name[: -len("_1H.json")]
            parts = stem.split("_")
            if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
                continue
            base = "_".join(parts[:-2])
            insts.append(f"{base}-USDT-SWAP")
    if not insts:
        return {}
    out: dict[str, int] = {}
    t0 = time.time()

    def _one(inst: str) -> tuple[str, int]:
        try:
            rows = ensure_candles(
                inst, "1H", limit=tip_limit + 5, tip_limit=tip_limit, refresh_tip=True
            )
            return inst, len(rows or [])
        except Exception:
            rows = load_stored_candles(inst, "1H")
            return inst, len(rows or [])

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = [ex.submit(_one, i) for i in insts]
        for f in as_completed(futs):
            inst, n = f.result()
            out[inst] = n
    print(
        f"tip 1H done n={len(out)} sec={time.time() - t0:.1f} workers={workers}",
        flush=True,
    )
    return out


def _panel_for_hour(hour_ts: int) -> dict[str, list[list[str]]]:
    """Load local 1H rows; keep insts that have hour_ts and hour_ts-24h."""
    need = {hour_ts, hour_ts - 24 * HOUR_MS, hour_ts - HOUR_MS}
    panel: dict[str, list[list[str]]] = {}
    cdir = ROOT / "data" / "candles"
    for p in sorted(cdir.glob("*_USDT_SWAP_1H.json")):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        base = "_".join(parts[:-2])
        inst = f"{base}-USDT-SWAP"
        rows = load_stored_candles(inst, "1H")
        if not rows:
            continue
        by = {int(r[0]): r for r in rows}
        if all(t in by for t in need):
            panel[inst] = rows
    return panel


def _bt_picks(
    maps: dict,
    hour_ts: int,
    *,
    gates: dict,
    deny: set[str],
    vol_idx,
    list_times: dict[str, int] | None,
) -> dict:
    board = bt.board_open24(maps, hour_ts, vol_idx=vol_idx, min_board_vol=gates["min_vol"])
    rets = dict(board.get("rets") or {})
    vols = dict(board.get("vols") or {})
    if not rets:
        return {"rets": {}, "vols": {}, "raw_top": [], "pool_top": [], "picks": [], "disp": 0.0}

    vals = list(rets.values())
    disp = max(vals) - min(vals) if vals else 0.0
    raw_top = raw_board_top_n(rets, top_n=gates["top_n"], long_board=False)

    # pool_top with deny / age / max_abs walk
    ranked = sorted(rets.items(), key=lambda x: x[1])
    pool: list[str] = []
    min_age = float(gates["min_list_age_days"] or 0)
    for inst, rr in ranked:
        if inst in deny:
            continue
        if min_age > 0 and list_times:
            lt = list_times.get(inst)
            if lt and (hour_ts - int(lt)) < min_age * 86_400_000:
                continue
        if abs(float(rr)) >= gates["max_abs_ret"]:
            continue
        pool.append(inst)
        if len(pool) >= gates["top_n"]:
            break

    prev_board = bt.board_open24(
        maps, hour_ts - HOUR_MS, vol_idx=vol_idx, min_board_vol=gates["min_vol"]
    )
    prev_rets = dict(prev_board.get("rets") or {})
    prev_ranked = sorted(prev_rets.items(), key=lambda x: x[1])
    prev_pool: list[str] = []
    for inst, rr in prev_ranked:
        if inst in deny:
            continue
        if min_age > 0 and list_times:
            lt = list_times.get(inst)
            if lt and (hour_ts - int(lt)) < min_age * 86_400_000:
                continue
        if abs(float(rr)) >= gates["max_abs_ret"]:
            continue
        prev_pool.append(inst)
        if len(prev_pool) >= gates["top_n"]:
            break

    picks: list[dict] = []
    if disp < gates["min_disp"]:
        return {
            "rets": rets,
            "vols": vols,
            "raw_top": raw_top,
            "pool_top": pool,
            "prev_pool": prev_pool,
            "picks": [],
            "disp": disp,
            "skip": "disp",
        }

    for inst in pool:
        rr = float(rets[inst])
        ar = abs(rr)
        reasons: list[str] = []
        if ar < gates["min_abs_ret"]:
            reasons.append("min_abs")
        if rr >= 0:
            reasons.append("not_loser")
        if float(vols.get(inst) or 0) < gates["min_vol"]:
            reasons.append("vol")
        if gates["displace"] and prev_rets:
            if not passes_board_displace(
                inst,
                now_top=pool,
                now_rets=rets,
                prev_top=prev_pool,
                prev_rets=prev_rets,
                long_board=False,
            ):
                reasons.append("displace")
        picks.append(
            {
                "inst": inst,
                "ret": rr,
                "ok": not reasons,
                "reasons": reasons,
            }
        )
    return {
        "rets": rets,
        "vols": vols,
        "raw_top": raw_top,
        "pool_top": pool,
        "prev_pool": prev_pool,
        "picks": picks,
        "disp": disp,
        "skip": None,
    }


def _sym(inst: str) -> str:
    return str(inst).split("-")[0]


def main() -> int:
    hour_key = (os.environ.get("BT_HOUR") or "").strip() or _prev_hour_key()
    hour_ts = _hour_key_ts(hour_key)
    rec = _load_recommend()
    gates = _gates(rec)
    deny = _load_deny(rec) if gates["deny_enabled"] else set()

    print(f"compare hour={hour_key} ts={hour_ts}", flush=True)
    print(
        f"gates top_n={gates['top_n']} min_abs={gates['min_abs_ret']} "
        f"disp={gates['min_disp']} displace={gates['displace']} deny={len(deny)}",
        flush=True,
    )

    skip_tip = str(os.environ.get("BT_SKIP_TIP") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not skip_tip:
        _tip_1h_universe(
            tip_limit=int(os.environ.get("BT_TIP_LIMIT") or 40),
            workers=int(os.environ.get("BT_TIP_WORKERS") or 12),
        )

    panel = _panel_for_hour(hour_ts)
    print(f"panel usable for hour n={len(panel)}", flush=True)
    maps = bt._maps(panel)
    vol_idx = bt.build_vol_prefix(maps)

    list_times: dict[str, int] = {}
    try:
        from okxuai.history import load_list_times

        list_times = dict(load_list_times() or {})
    except Exception:
        try:
            from okxuai.history import ensure_list_times

            list_times = dict(ensure_list_times() or {})
        except Exception:
            list_times = {}

    bt_side = _bt_picks(
        maps, hour_ts, gates=gates, deny=deny, vol_idx=vol_idx, list_times=list_times
    )
    bt_ok = [p["inst"] for p in bt_side["picks"] if p.get("ok")]

    live_hit = _find_live_snap(hour_key)
    live_account = live_hit[0] if live_hit else None
    live_snap = live_hit[1] if live_hit else None
    live_rets = dict(((live_snap or {}).get("board_freeze") or {}).get("rets") or {})
    live_kind = str(((live_snap or {}).get("board_freeze") or {}).get("kind") or "")
    live_top = raw_board_top_n(live_rets, top_n=gates["top_n"], long_board=False) if live_rets else []
    live_legs = []
    if live_snap:
        legs = live_snap.get("open_legs") or []
        if isinstance(legs, list):
            for x in legs:
                if isinstance(x, dict) and x.get("inst_id"):
                    live_legs.append(str(x["inst_id"]))
                elif isinstance(x, str):
                    # latest may store open_legs as count only — skip
                    pass
        # Prefer session-matched entries from state if snap legs empty
        if not live_legs and live_account:
            st = ROOT / "runs" / "accounts" / live_account / "live_board_crush_state.json"
            if st.exists():
                raw = json.loads(st.read_text(encoding="utf-8"))
                sess = f"{hour_key[:10]}_h{hour_key[-2:]}"
                for leg in raw.get("open_legs") or []:
                    if str(leg.get("session_key") or "") == sess:
                        live_legs.append(str(leg.get("inst_id")))

    diffs: list[str] = []
    if not live_snap:
        diffs.append("no_live_snap_for_hour")
    else:
        only_live = [x for x in live_top if x not in bt_side["raw_top"]]
        only_bt = [x for x in bt_side["raw_top"] if x not in live_top]
        if only_live or only_bt:
            diffs.append(
                f"raw_top_mismatch live_only={[ _sym(x) for x in only_live]} "
                f"bt_only={[ _sym(x) for x in only_bt]}"
            )
        if live_kind and live_kind != "1h":
            diffs.append(f"rank_source live={live_kind} bt=1h_open24 (known parity gap)")
        live_set = set(live_legs)
        bt_set = set(bt_ok)
        if live_set or bt_set:
            if live_set - bt_set or bt_set - live_set:
                diffs.append(
                    f"entries live_only={[ _sym(x) for x in live_set - bt_set]} "
                    f"bt_only={[ _sym(x) for x in bt_set - live_set]}"
                )

    report = {
        "hour_key": hour_key,
        "hour_ts": hour_ts,
        "gates": gates,
        "deny_n": len(deny),
        "panel_n": len(panel),
        "live": {
            "account": live_account,
            "kind": live_kind,
            "raw_top": live_top,
            "raw_top_sym": [_sym(x) for x in live_top],
            "entries": live_legs,
            "entries_sym": [_sym(x) for x in live_legs],
            "n_rets": len(live_rets),
            "action": (live_snap or {}).get("action"),
            "equity": (live_snap or {}).get("equity"),
        },
        "bt": {
            "kind": "1h_open24",
            "disp": bt_side.get("disp"),
            "skip": bt_side.get("skip"),
            "raw_top": bt_side.get("raw_top"),
            "raw_top_sym": [_sym(x) for x in bt_side.get("raw_top") or []],
            "pool_top_sym": [_sym(x) for x in bt_side.get("pool_top") or []],
            "picks_ok": bt_ok,
            "picks_ok_sym": [_sym(x) for x in bt_ok],
            "picks": bt_side.get("picks"),
            "n_rets": len(bt_side.get("rets") or {}),
        },
        "diffs": diffs,
        "parity_note": (
            "Live default freeze=ticker; BT=1H open24. "
            "Displace cold-start now uses 1H proxy. "
            "Entry mismatch may be ticker-vs-1H rank, not a sizing bug."
        ),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("--- LIVE ---", flush=True)
    print(
        f"  account={live_account} kind={live_kind or '-'} "
        f"top={report['live']['raw_top_sym']} entries={report['live']['entries_sym']}",
        flush=True,
    )
    print("--- BT ---", flush=True)
    print(
        f"  n_rets={report['bt']['n_rets']} disp={report['bt']['disp'] and report['bt']['disp']*100:.2f}% "
        f"top={report['bt']['raw_top_sym']} ok={report['bt']['picks_ok_sym']}",
        flush=True,
    )
    print("--- DIFFS ---", flush=True)
    if diffs:
        for d in diffs:
            print(f"  ! {d}", flush=True)
    else:
        print("  (none)", flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
