"""ugl_dom: majors thr-long AND freeze-gainer 可开明显强于冻跌可开空 → 冻涨开多;
else same as baseline thr_no_entry (不开仓).
"""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "ugl_dom"

SPEC = MajorUpSpec(
    kind="ugl_dom",
    label="ugl_dom：日开涨达标且冻涨可开明显强于冻跌→冻涨开多，否则不开",
    thr_no_entry=False,
    freeze=True,
    long_board=True,
    entry_side="long",
    write_side_long=True,
    flat_short_on_major_up=None,
    force_flip_long_off=True,
    dominate_gainer_vs_loser=True,
    regime="ugl_dom_long_gainers",
)
