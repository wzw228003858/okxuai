"""ugs: day-open thr long → freeze 涨幅榜, enter short."""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "ugs"

SPEC = MajorUpSpec(
    kind="ugs",
    label="ugs：日开涨达标→冻涨幅榜开空",
    thr_no_entry=False,
    freeze=True,
    long_board=True,
    entry_side="short",
    write_side_long=False,
    # Keep overnight/open shorts; allow new shorts while majors up
    flat_short_on_major_up=False,
    force_flip_long_off=True,
    regime="ugs_short_gainers",
)
