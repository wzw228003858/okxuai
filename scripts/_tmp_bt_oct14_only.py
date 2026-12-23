# -*- coding: utf-8 -*-
from __future__ import annotations
import json, os, sys, traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
LOG = ROOT / "runs" / "bt_flows" / "_tmp_oct14_bt_err.txt"

BJ = timezone(timedelta(hours=8))

def main() -> None:
    import _overnight_ac_opt_loop as ovn
    from _bt_hour_as_open0 import freeze_path_for_hour, inject_freeze_opens
    from _live_bt_reconcile_flip05 import BOOK_REC, _full_ac_stack_kwargs
    from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec

    day = "2026-10-14"
    day0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    keep_ms = int(day0.timestamp() * 1000)
    last_ms = int((day0 + timedelta(hours=6)).timestamp() * 1000)
    ovn._WORKER.clear()
    print("init panel", flush=True)
    ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
    stamps = [t for t in ovn._WORKER["stamps_all"] if keep_ms <= t <= last_ms]
    print(f"stamps in window n={len(stamps)} first={stamps[:2]} last={stamps[-2:]}", flush=True)
    maps = ovn._WORKER["maps"]
    for h in (0, 1):
        fp = freeze_path_for_hour(day0.replace(hour=h))
        print("freeze", fp.name, fp.is_file(), flush=True)
        if fp.is_file():
            inject_freeze_opens(maps, int(day0.replace(hour=h).timestamp() * 1000), freeze_path=fp)
    rec = json.loads((ROOT / "runs" / BOOK_REC["D"]).read_text(encoding="utf-8"))
    ov = apply_spec_to_bt_kwargs({}, get_spec("off"))
    ov.update(_full_ac_stack_kwargs(rec))
    ov.update(
        dict(
            bj01_entry_hours=(0, 1),
            bj01_rev_entry=True,
            eod_flat=False,
            keep_trades=True,
            stop_at_min_eq=False,
            bj01_log_picks=True,
            eq0=250.0,
        )
    )
    end = (day0 + timedelta(days=1)).date().isoformat()
    ovn._win = lambda lab, s=day, e=end: ("h", s, e)  # type: ignore
    print("run...", flush=True)
    out = ovn._run_one(("cmp14b", "A", "oct", ov, "1m"))
    print("OUT", json.dumps({k: out.get(k) for k in ("n_enter", "equity_end", "error", "n_trail", "n_sl")}, ensure_ascii=False), flush=True)
    if out.get("error"):
        print("ERR", out["error"], flush=True)
    tp = ROOT / "runs" / "bt_flows" / "F_trades_cmp14b_oct.json"
    if tp.is_file():
        tr = json.loads(tp.read_text(encoding="utf-8"))
        print(f"trades n={len(tr)}", flush=True)
        for t in tr:
            print(
                f"  {t.get('entry_bj')}->{t.get('exit_bj')} {t.get('side')} "
                f"{t.get('inst')} {t.get('reason')} pnl={t.get('pnl')}",
                flush=True,
            )
    for row in out.get("bj01_pick_log") or []:
        if int(row.get("bj_h") or -1) in (0, 1):
            print(f"PICK h={row.get('bj_h')} side={row.get('dominate')}", flush=True)
            for p in row.get("post") or []:
                print(f"  {p.get('side')} {p.get('inst')} rr={p.get('rr')}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        LOG.write_text(tb, encoding="utf-8")
        print(tb, flush=True)
        raise
