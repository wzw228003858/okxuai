# -*- coding: utf-8 -*-
import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
t = json.loads(
    (FLOW / "F_probe_bj01_aave_exit_wifseed_screen_tight.json").read_text(
        encoding="utf-8"
    )
)
hits = t["all_hits"]
print(
    f"soft8 fire={len(hits)} miskill={t['n_miskill']} "
    f"saved={t['n_saved_base_loss']}"
)
print("miskills list:", t.get("miskills"))
for h in hits:
    pnl = h.get("base_pnl", h.get("pnl"))
    reason = h.get("base_reason") or h.get("reason")
    print(
        f"  {h['lab']:6} {h['inst'].split('-')[0]:6} "
        f"soft={h.get('soft_peak_hold_m')} base={reason} "
        f"pnl={pnl} tag={h['tag']}"
    )

b = json.loads(
    (FLOW / "F_probe_bj01_aave_block_vs_base_pnl.json").read_text(encoding="utf-8")
)
print(
    f"block n_miskill={b['n_miskill']} "
    f"sum_delta_block_vs_noblock={b['sum_delta_block_minus_noblock']}"
)
neg = [r for r in b["rows"] if r["delta"] < 0]
print(
    "block worse than base (still base loss):",
    [(r["sym"], r["delta"], r["base_reason"]) for r in neg],
)

loose = json.loads(
    (FLOW / "F_probe_bj01_aave_exit_wifseed_screen.json").read_text(encoding="utf-8")
)
print(
    f"loose prior: fire={loose.get('n_aave_fire')} "
    f"miskill={loose.get('n_miskill')}"
)
for m in loose.get("miskills") or []:
    print(
        "  LOOSE_MISKILL",
        m.get("lab"),
        m.get("inst", "").split("-")[0],
        "pnl",
        m.get("base_pnl", m.get("pnl")),
        "soft",
        m.get("soft_peak_hold_m"),
    )
