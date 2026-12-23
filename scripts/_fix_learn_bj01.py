# -*- coding: utf-8 -*-
from pathlib import Path

p = Path(r"D:\okxuai\.cursor\rules\bt-f-learnings.mdc")
good = (
    "结构刀 `bj01_rev`（新规重测8月；种子500复利）。"
    "预算=当时剩余权益；占位少开；对面池可补位；1H门控触了走1m定时刻。实盘未改。\n"
    "`A_bj01` 台账 bj01开板 aug26=2037.9(66.6)"
    "（旧试水524.2；vs ugl_dom carry 352.6，Δ+1685.3）。其余2–7月未跑。\n"
)
lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
out = []
for ln in lines:
    if "新规重测8月" in ln or "aug26=2037.9" in ln:
        continue
    if "先试8月" in ln and "bj01" in ln.replace("\x08", "b"):
        continue
    if "写入台账变体" in ln and "bj01" in ln.replace("\x08", "b"):
        continue
    if ln.startswith("- 24年1月、2月没有 1 秒"):
        out.append(good)
    out.append(ln)
p.write_text("".join(out), encoding="utf-8")
t = p.read_text(encoding="utf-8")
assert "`bj01_rev`" in t and "`A_bj01`" in t and "2037.9" in t
print("ok")
