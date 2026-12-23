#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build Strategy-C ledger script from B file (ASCII-only transforms)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
B = ROOT / "scripts" / "_rebuild_b_stars_ledger.py"
# Use git or the pre-migration content: re-copy from B then we need the OLD B.
# Instead read F_C seed was from B before ACTIVE emptied — regenerate from
# a template embedded below by reading current B and swapping role blocks.

OUT = ROOT / "scripts" / "_rebuild_c_stars_ledger.py"


def main() -> None:
    # Start from a fresh copy of the B file that still has full NOTES/SRC/build,
    # then force C identity + C ACTIVE list.
    # Current B already has empty ACTIVE — copy NOTES/SRC/build from it,
    # then inject C-specific header/ACTIVE.
    t = B.read_text(encoding="utf-8")
    # Revert B-specific overnight header back to a template we rewrite
    t = t.replace("F_B_STARS_LEDGER.json", "F_C_STARS_LEDGER.json")
    t = t.replace("F_B_STARS_LEDGER.md", "F_C_STARS_LEDGER.md")
    t = t.replace("_rebuild_b_stars_ledger.py", "_rebuild_c_stars_ledger.py")
    t = t.replace("ACTIVE_B_STARS", "ACTIVE_C_STARS")
    t = t.replace("Strategy-B", "Strategy-C")
    t = t.replace("Strategy B", "Strategy C")
    t = t.replace("# F Strategy B", "# F Strategy C")
    t = t.replace('"framing": "insurance"', '"framing": "a_supplement"')
    t = t.replace('"crash_help": "B_eq > A_eq"', '"crash_help": "C_eq > A_eq"')
    # Force C active stars (A supplement)
    import re

    t = re.sub(
        r"ACTIVE_C_STARS: list\[str\] = \[.*?\]",
        'ACTIVE_C_STARS: list[str] = [\n    "t03_a7g15",\n]',
        t,
        count=1,
        flags=re.S,
    )
    # Remove migrated markers from KICKED for C (t03 is the star)
    t = t.replace(
        '    # 已迁 C（A补充，非本台账在册）\n    "t03_a7g15",\n    "thr03_flong_dsl2",\n',
        '    # thr03 family kept for kicked display; living star is t03_a7g15\n    "thr03_flong_dsl2",\n',
    )
    # stack note
    t = t.replace(
        "B=保险腿（不绑A栈）。平常月可平/略亏（≥500非必须，拖累有软上限）；"
        "崩月要 B>A（HELP），满额对冲仅STRONG参考；"
        "禁止崩月SYNC假保险；保费勿连环自爆。"
        "t03_a7g15类Jun强补/平常月破保本=候选可降权或危险态开。"
        "踢：崩月SYNC + 同组合去重/降权；不因Mar/Apr破保本硬踢。",
        "C=A补充（原B thr03族迁入）。非反向保险；"
        "主星 t03_a7g15；崩月对照 HELP/SYNC；平常月破保本可降权/危险态叠A。"
        "踢：崩月SYNC + 去重/降权；不因Mar/Apr破保本硬踢。",
    )
    # docstring role
    t = t.replace(
        "True inverse insurance (2026-09-22 reset):\n"
        "  - Align against A's short exposure / flip-long failure (NOT thr03 A-derivative)\n"
        "  - Crash months: need B > A (HELP); full |A| cover = STRONG only\n"
        "  - A-win months: soft drag ok; COST (eq < EQ0-250) expensive\n"
        "  - Old thr03 star t03_a7g15 migrated to Strategy C (A supplement)\n",
        "A-supplement (2026-09-22 migrate from old B):\n"
        "  - Same-family thr03 amplify; NOT inverse insurance\n"
        "  - Living star: t03_a7g15\n"
        "  - Crash labels HELP/SYNC for contrast with A\n",
    )
    # title goal line in render_md — may still say 保险腿; fix common patterns
    t = t.replace("明星台账（保险腿）", "明星台账（A补充）")
    t = t.replace(
        "**目标（保险）**：平常月可平/略亏（≥500 非必须）；崩月 `B>A`=HELP（不必盖满|A|）；满额对冲仅 STRONG 参考；拖累软上限 / 保费自伤要看。",
        "**目标（A补充）**：原B明星迁入；与A同族 thr03 放大；崩月可叠A减灾，**不是**反向保险腿。",
    )
    t = t.replace(
        "踢规则：崩月 SYNC（B≤A）或 `KICKED`（去重/降权）；**不因**平常月破保本踢。",
        "踢规则：崩月 SYNC（C≤A）或 `KICKED`；**不因**平常月破保本踢。",
    )
    t = t.replace(
        '"t03_a7g15": "主保险候选：Jun944 HELP/STRONG；Aug459 HELP；Mar/Apr 略拖可降权或危险态开",',
        '"t03_a7g15": "C主星/A补充：原B明星；Jun944；Aug459弱HELP；可危险态叠A",',
    )
    # Living B comment leftover
    t = t.replace(
        "# Living B = inverse/long insurance only (binv* overnight). Empty until a star PASSes.\n"
        "# Historical thr03 / b1 / b2 names stay in KICKED for ingest display.\n",
        "# Living C = A-supplement thr03 star migrated from old B.\n",
    )
    OUT.write_text(t, encoding="utf-8")
    print("wrote", OUT, "bytes", OUT.stat().st_size)
    assert "F_C_STARS_LEDGER" in t
    assert "ACTIVE_C_STARS" in t
    assert '"t03_a7g15"' in t


if __name__ == "__main__":
    main()
