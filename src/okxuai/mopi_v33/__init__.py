"""三币磨皮策略 v3.3 回测包（与 board-crush 解耦）。"""

from .params import MopiParams, load_params
from .engine import run_backtest

__all__ = ["MopiParams", "load_params", "run_backtest"]
