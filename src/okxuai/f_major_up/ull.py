"""ull: day-open thr long → freeze 跌幅榜, enter long."""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "ull"

SPEC = MajorUpSpec(
    kind="ull",
    label="ull：日开涨达标→冻跌幅榜开多",
    thr_no_entry=False,
    freeze=True,
    long_board=False,
    entry_side="long",
    write_side_long=True,
    flat_short_on_major_up=None,
    force_flip_long_off=True,
    regime="ull_long_losers",
)
