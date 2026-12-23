# -*- coding: utf-8 -*-
import json
from pathlib import Path

d = json.loads(
    Path("runs/bt_flows/F_probe_bj01_pnut_exit_jan25_sep26.json").read_text(
        encoding="utf-8"
    )
)
months = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
print("月\t基线\tpnut\tΔ\tpnut火")
for m in months:
    r = d["by_lab"][m]
    print(
        f"{m}\t{r['ledger_eq']}\t{r['eq']}\t{r['delta']:+.1f}\t{r['n_pnut_exit']}"
    )
print(
    f"合计\t{d['sum_ledger']}\t{d['sum_eq']}\t{d['sum_delta']:+.1f}\t{d['n_pnut_exit_total']}"
)
print(f"链\t{d['chain_ledger']}\t{d['chain']}\t—\t—")
print(f"最差月Δ\t{d['worst_delta']}")
