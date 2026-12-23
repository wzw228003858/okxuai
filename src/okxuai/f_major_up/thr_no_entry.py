"""Baseline 1m: day-open thr long → no new entries rest of BJ day.

Fine track: day_open / majors last / divx / fill_px / entry mid-hour → 1m.
"""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "1m"

SPEC = MajorUpSpec(
    kind="1m",
    label="基线1m：日开涨达标后不开，侧向翻不成多、也不开多（major_up_thr_no_entry；现价1m）",
    thr_no_entry=True,
    freeze=False,
    regime="major_up_thr_no_entry",
)
