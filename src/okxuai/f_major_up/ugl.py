"""ugl: day-open thr long → freeze 涨幅榜, enter long."""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "ugl"

SPEC = MajorUpSpec(
    kind="ugl",
    label="ugl：日开涨达标→冻涨幅榜开多",
    thr_no_entry=False,
    freeze=True,
    long_board=True,
    entry_side="long",
    write_side_long=True,
    flat_short_on_major_up=None,  # keep book base (usually flat shorts)
    force_flip_long_off=True,
    regime="ugl_long_gainers",
)
