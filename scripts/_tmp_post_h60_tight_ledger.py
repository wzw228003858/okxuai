# -*- coding: utf-8 -*-
"""After full-window aave re-run: promote seed, block tables, rebuild ledger notes."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
PROBE = FLOW / "F_probe_bj01_aave_exit_jan25_sep26.json"


def main() -> None:
    if not PROBE.exists():
        raise SystemExit(f"missing {PROBE}")
    p = json.loads(PROBE.read_text(encoding="utf-8"))
    if int(p.get("n_ok") or 0) < 21:
        raise SystemExit(f"probe incomplete n_ok={p.get('n_ok')}")
    print(
        f"probe ok sum={p.get('sum_eq')} chain={p.get('chain')} "
        f"d_vs_old={p.get('sum_delta')} aave_n={p.get('n_aave_exit_total')}",
        flush=True,
    )
    for cmd in (
        [sys.executable, str(ROOT / "scripts" / "_tmp_promote_aave_seed.py")],
        [sys.executable, str(ROOT / "scripts" / "_tmp_special_exit_block_tables.py")],
    ):
        print("+", " ".join(cmd), flush=True)
        subprocess.check_call(cmd, cwd=str(ROOT))

    # refresh stack_note numbers in rebuild from probe
    rebuild = (ROOT / "scripts" / "_rebuild_d_stars_ledger.py").read_text(encoding="utf-8")
    old_snip = (
        "2026-10-22 aave_exit 换锚：多单 soft8（前2h软峰≥1%且首次摸1%≥8m；持仓≥4h；峰<3%；"
        "rc≤−5%仍红；首次rc≤−1%后未收复；峰≥3%作废）。合计 16514.1→16779.4，链式 458615.2→719150.5；"
        "触发12/误杀0。旧 wif 月表踢入附录。"
        "连续年仍为 wif 栈数（28519.1），aave 未按现栈重跑。"
    )
    new_snip = (
        f"2026-10-22 h60收紧后全窗换锚：min_mae=5.5%+bounce≤5%（叠 aave soft8 栈）。"
        f"合计 →{p.get('sum_eq')}，链式 →{p.get('chain')}。"
        f"旧 aave 月表（16779.4/719150.5）作废重锚。连续年仍为 wif 栈数（未重跑）。"
    )
    if old_snip in rebuild:
        (ROOT / "scripts" / "_rebuild_d_stars_ledger.py").write_text(
            rebuild.replace(old_snip, new_snip), encoding="utf-8"
        )
        print("patched stack_note in rebuild", flush=True)
    else:
        print("WARN: stack_note snip not found; rebuild will use existing note", flush=True)

    # update promote note
    seed_py = ROOT / "scripts" / "_tmp_promote_aave_seed.py"
    txt = seed_py.read_text(encoding="utf-8")
    if 'NOTE = "2026-10-22 promote aave_exit soft8"' in txt:
        seed_py.write_text(
            txt.replace(
                'NOTE = "2026-10-22 promote aave_exit soft8"',
                'NOTE = "2026-10-22 h60 mae5.5%+bounce5% full-window reanchor"',
            ),
            encoding="utf-8",
        )
        subprocess.check_call([sys.executable, str(seed_py)], cwd=str(ROOT))

    subprocess.check_call(
        [sys.executable, str(ROOT / "scripts" / "_rebuild_d_stars_ledger.py")],
        cwd=str(ROOT),
    )
    print("DONE ledger+special-exit tables", flush=True)


if __name__ == "__main__":
    main()
