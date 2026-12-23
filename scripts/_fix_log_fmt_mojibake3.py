# -*- coding: utf-8 -*-
from pathlib import Path
import re

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
t = p.read_text(encoding="utf-8")

def fix_arrow(s: str) -> str:
    return re.sub(r"\(%s.{1,12}s\)", "(%s->%s)", s)

t2 = t
t2 = re.sub(r'"loss-day streak[^"]+"', lambda m: fix_arrow(m.group(0)), t2)
t2 = re.sub(r'"BJ open flat_all[^"]+"', lambda m: fix_arrow(m.group(0)), t2)
# emdash junk before words in %s logs
t2 = re.sub(r'(%s: %s ).{1,4}(retry clipped)', r"\1-> \2", t2)
t2 = re.sub(r'(%s: %s ).{1,4}(reconcile by)', r"\1-> \2", t2)
t2 = re.sub(r'(%s: %s ).{1,4}(market reduce)', r"\1-> \2", t2)
t2 = re.sub(r'(%s: %s ).{1,4}(try market)', r"\1-> \2", t2)
t2 = re.sub(r'(%s %s: %s ).{1,4}(market reduce all)', r"\1-> \2", t2)
t2 = re.sub(r'(%s ).{1,4}(sibling legs)', r"\1-> \2", t2)
t2 = re.sub(r'(failed ).{1,4}(abort)', r"\1-> \2", t2)
t2 = re.sub(r'(failed ).{1,4}(restore SL)', r"\1-> \2", t2)
p.write_text(t2, encoding="utf-8")
print("changed", t != t2)
for i, line in enumerate(t2.splitlines(), 1):
    if "loss-day streak reset" in line and "pnl=" in line:
        print(i, line.strip())
