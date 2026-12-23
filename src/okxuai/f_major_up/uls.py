"""uls: day-open thr long → freeze 跌幅榜, enter short."""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "uls"

SPEC = MajorUpSpec(
    kind="uls",
    label="uls：日开涨达标→冻跌幅榜开空",
    thr_no_entry=False,
    freeze=True,
    long_board=False,
    entry_side="short",
    write_side_long=False,
    # Keep open shorts; allow new shorts while majors up (same as ugs)
    flat_short_on_major_up=False,
    force_flip_long_off=True,
    regime="uls_short_losers",
)
