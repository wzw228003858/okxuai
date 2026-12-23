#!/usr/bin/env python3
"""Promote F_OLDPATH_1S_* filled months into living 基线1m sidecars.

User (2026-09-27): prior ledger「基线1s」runs used BT_FINE_BAR=1m → same
price track as 基线1m. Do not re-BT those months; copy eqs into 1M seeds.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"


def _load(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write(p: Path, data: dict) -> None:
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _merge_month(dst: dict, lab: str, cell: dict, *, overwrite: bool) -> bool:
    if not isinstance(cell, dict) or cell.get("eq") is None:
        return False
    if lab in dst and not overwrite:
        return False
    new = {
        "eq": float(cell["eq"]),
        "src": list(cell.get("src") or []) + ["promoted_from_1s_equiv_1m"],
    }
    if cell.get("dd") is not None:
        new["dd"] = float(cell["dd"])
    dst[lab] = new
    return True


def promote_a(*, overwrite: bool = False) -> list[str]:
    src = _load(FLOW / "F_OLDPATH_1S_A_SEED.json")
    dst_path = FLOW / "F_OLDPATH_1M_A_SEED.json"
    dst = _load(dst_path)
    star = "a5g05_cs2_mfb10"
    src_m = ((src.get(star) or {}).get("1s") or {})
    if not src_m and isinstance(src.get(star), dict):
        # flat months under star
        src_m = {
            k: v
            for k, v in (src.get(star) or {}).items()
            if isinstance(v, dict) and "eq" in v
        }
    bucket = dst.setdefault(star, {}).setdefault("1m", {})
    done = []
    for lab, cell in src_m.items():
        if _merge_month(bucket, lab, cell, overwrite=overwrite):
            done.append(f"A/{lab}={float(cell['eq']):.1f}")
    _write(dst_path, dst)
    return done


def promote_c(*, overwrite: bool = False) -> list[str]:
    src = _load(FLOW / "F_OLDPATH_1S_C_SEED.json")
    dst_path = FLOW / "F_OLDPATH_1M_C_SEED.json"
    dst = _load(dst_path)
    star_src = "t03_a7g15_1s"
    star_dst = "t03_a7g15_1m"
    src_m = src.get(star_src) or {}
    bucket = dst.setdefault(star_dst, {})
    done = []
    for lab, cell in src_m.items():
        if _merge_month(bucket, lab, cell, overwrite=overwrite):
            done.append(f"C/{lab}={float(cell['eq']):.1f}")
    _write(dst_path, dst)
    return done


def main() -> int:
    # 用户确认：台账「基线1s」填数（BT_FINE_BAR=1m）≡ 现网基线1m → 以 1S 为准覆盖写入 1M
    a = promote_a(overwrite=True)
    c = promote_c(overwrite=True)
    print("promoted A:", a or "(none)")
    print("promoted C:", c or "(none)")
    a1 = ((_load(FLOW / "F_OLDPATH_1M_A_SEED.json").get("a5g05_cs2_mfb10") or {}).get("1m") or {})
    c1 = _load(FLOW / "F_OLDPATH_1M_C_SEED.json").get("t03_a7g15_1m") or {}
    print("A 1m months:", {k: a1[k].get("eq") for k in sorted(a1)})
    print("C 1m months:", {k: c1[k].get("eq") for k in sorted(c1)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
