"""Kicked baseline 1s (appendix): same thr_no_entry, fine track = 1s last."""
from __future__ import annotations

from .spec import MajorUpSpec

KIND = "1s"

SPEC = MajorUpSpec(
    kind="1s",
    label="已踢1s：现价1s + 日开涨达标后不开（对照附录）",
    thr_no_entry=True,
    freeze=False,
    regime="major_up_thr_no_entry",
)
