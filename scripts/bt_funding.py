#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lazy funding-rate book for 6-slot BT.

Short PnL += notional * rate (positive rate: shorts receive).

Synthetic long-hedge when rate <= hedge_thr is **off by default** (live
``funding_hedge_enabled=False``). Set ``hedge_enabled=True`` or
``BT_FUNDING_HEDGE=1`` to restore the old hedge-fee path.
"""
from __future__ import annotations

import os

from okxuai.funding import (
    extend_stored_funding,
    funding_index,
    load_stored_funding,
)

HEDGE_THR = -0.001


class FundingBook:
    def __init__(
        self,
        *,
        hedge_enabled: bool | None = None,
        hedge_thr: float = HEDGE_THR,
        hedge_fee_rt: float = 0.0016,
    ) -> None:
        self._idx: dict[str, list[tuple[int, float]]] = {}
        self.n_load = 0
        self.n_miss = 0
        self.n_hedge = 0
        self.n_hedge_fail = 0
        if hedge_enabled is None:
            hedge_enabled = str(os.environ.get("BT_FUNDING_HEDGE", "0") or "0").strip() in {
                "1",
                "true",
                "True",
                "YES",
                "yes",
            }
        self.hedge_enabled = bool(hedge_enabled)
        self.hedge_thr = float(hedge_thr)
        self.hedge_fee_rt = float(hedge_fee_rt)  # 2 * (0.0005+0.0003)

    def _ensure(self, inst: str) -> None:
        if inst in self._idx:
            return
        rows = load_stored_funding(inst)
        if len(rows) < 8:
            try:
                rows = extend_stored_funding(inst, target_days=420.0, pause=0.04)
            except Exception:
                rows = rows or []
        self._idx[inst] = funding_index(rows or [])
        self.n_load += 1
        if not self._idx[inst]:
            self.n_miss += 1

    def credit(
        self,
        inst: str,
        entry_ts: int,
        exit_ts: int,
        notional: float,
        *,
        avail_eq: float = 0.0,
        hedge_max_lever: float = 20.0,
    ) -> float:
        if notional <= 0 or exit_ts <= entry_ts:
            return 0.0
        self._ensure(inst)
        pnl = 0.0
        need = float(notional) / max(float(hedge_max_lever), 1e-9) * 1.05
        for t, rate in self._idx.get(inst) or []:
            if t <= int(entry_ts) or t > int(exit_ts):
                continue
            if self.hedge_enabled and rate <= self.hedge_thr:
                if float(avail_eq) >= need:
                    self.n_hedge += 1
                    pnl -= float(notional) * self.hedge_fee_rt
                else:
                    self.n_hedge_fail += 1
                    pnl += float(notional) * float(rate)
            else:
                pnl += float(notional) * float(rate)
        return pnl
