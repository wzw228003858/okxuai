# -*- coding: utf-8 -*-
from pathlib import Path

p = Path(r"D:/okxuai/scripts/_rebuild_d_stars_ledger.py")
t = p.read_text(encoding="utf-8")
start = t.find("# Living variants")
end = t.find("\ndef _last_eq_dd")
if start < 0 or end < 0:
    raise SystemExit(f"markers not found start={start} end={end}")
new_block = '''# Living variants (cool → display)
LIVING = [
    ("bj01_head1", "打板基线"),
]
# Kicked / archive (sidecar still on disk)
KICKED = [
    ("bj01_ps60_h1div", "已踢峰停60+禁H1div"),
    ("bj01_ps60", "已踢峰停60"),
    ("bj01_mm03", "已踢劣优0.3"),
    ("bj01_rev", "已踢开板对照"),
]

SEED_MAP = {
    "bj01_head1": FLOW / "F_OLDPATH_BJ01_HEAD1_A_SEED.json",
    "bj01_ps60_h1div": FLOW / "F_OLDPATH_BJ01_PS60_H1DIV_A_SEED.json",
    "bj01_ps60": FLOW / "F_OLDPATH_BJ01_PS60_A_SEED.json",
    "bj01_mm03": FLOW / "F_OLDPATH_BJ01_MM03_A_SEED.json",
    "bj01_rev": FLOW / "F_OLDPATH_BJ01_REV_A_SEED.json",
}

# Overnight tag prefixes used when seed missing
OVN_TAG = {
    "bj01_head1": "A_bj01_head1",
    "bj01_ps60_h1div": "A_bj01_ps60_h1div",
    "bj01_ps60": "A_bj01_ps60",
    "bj01_mm03": "A_bj01_mm03",
    "bj01_rev": "A_bj01_rev",
}


'''
p.write_text(t[:start] + new_block + t[end:], encoding="utf-8")
print("patched", start, end)
