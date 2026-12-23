#!/usr/bin/env python3
from pathlib import Path
from collections import defaultdict
from dotenv import dotenv_values
import sys

sys.path.insert(0, "scripts")
from run_live_book import discover_book_envs

acc = Path("accounts")
print("=== all *.env ===")
for p in sorted(acc.glob("*.env")):
    v = {str(k): str(x) for k, x in dict(dotenv_values(p)).items() if k}
    key = (v.get("OKX_LIVE_API_KEY") or v.get("OKX_API_KEY") or "").strip()
    print(
        f"{p.name}: BOOK={v.get('BOARD_BOOK','')} "
        f"CONFIRM={v.get('CONFIRM_LIVE','')} "
        f"key_set={bool(key)} tail={key[-4:] if len(key)>=4 else '-'} "
        f"REC={v.get('BOARD_RECOMMEND','(runner-forced)')}"
    )

print("=== discovery ===")
a = discover_book_envs("A", acc)
c = discover_book_envs("C", acc)
print("A loads:", [x[0] for x in a] or "(none)")
print("C loads:", [x[0] for x in c] or "(none)")

fp_map = defaultdict(list)
for book, rows in (("A", a), ("C", c)):
    for aid, path in rows:
        v = dict(dotenv_values(path))
        k = (v.get("OKX_LIVE_API_KEY") or v.get("OKX_API_KEY") or "").strip()
        if k:
            fp_map[k].append(f"{book}:{aid}")
        else:
            print(f"WARN empty key: {book}:{aid}")
        conf = str(v.get("CONFIRM_LIVE") or "").strip().lower()
        if conf not in {"yes", "1", "true", "y", "on"}:
            print(f"WARN CONFIRM_LIVE missing/false: {book}:{aid}")

print("=== collisions ===")
bad = False
for _k, owners in fp_map.items():
    if len(owners) > 1:
        print("COLLISION", owners)
        bad = True
if not bad and fp_map:
    print("OK distinct keys")
elif not fp_map:
    print("WARN no keys in A/C envs")
