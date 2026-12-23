<div align="center">

<img src="docs/assets/logo.png" alt="OKXUAI" width="112" />

# OKXUAI

**Automated trading for OKX perpetual swaps**

Market-wide selection · Multi-account execution · Backtest and live on the same rules

[中文](README.md)

</div>

## Overview

OKXUAI is an automated trading system for OKX USDT perpetual swaps. At each Beijing-time hour it scans the market, builds a liquidity-ranked universe, selects instruments from the gainers and losers board, and places orders. While positions are open it monitors stop-loss, trailing stops, and process exits. A local chart shows the board, positions, and fills.

The system has three parts:

- **Market data and selection.** The universe is the live USDT-swap market. The board is frozen on the hour. Instruments are ranked by the trailing 24-hour quote volume, and the top 250 form the pool used for the move ranking.
- **Execution.** One live process manages multiple accounts. Direct accounts follow one shared plan. Inverse accounts take the opposite side of the same instruments.
- **Research.** Backtests use the same selection, sizing, and exit rules as live trading, with equity compounded from current equity.

The current primary strategy is **D board-crush**. Entries are taken at Beijing time 00:00 and 01:00. There is no fixed take-profit. Positions are managed with a hard stop and a trailing stop.

## Capabilities

| Area | What it does |
| --- | --- |
| Market-wide selection | Scans listed USDT perpetual swaps. Newly listed instruments can enter once they have candles. |
| Hourly board freeze | Freezes the board at the hour and reuses that board for later fills in the same hour. |
| Multi-account | One process manages several accounts from one shared entry plan. |
| Direct and inverse | `D_*` accounts trade the plan. `A_*` accounts join the same process and invert it. |
| Exits | Hard stop, trailing stop, and exits for specific position paths. |
| Risk controls | Per-instrument stop cooldown, funding filters, compounded sizing, and a risk sleeve. |
| Backtesting | Replays historical candles and resolves stop and trailing-stop order on finer bars. |
| Chart | Local chart for the board, positions, and fills. |
| Deployment | Run from Python, or package a Windows executable. |

## Layout

| Path | Contents |
| --- | --- |
| `src/okxuai/` | Market client, board, live trader, and backtest engine |
| `scripts/` | Live runners, backtests, and packaging |
| `runs/` | Strategy parameters and ledger notes |
| `web/` | Chart page |
| `accounts/` | Account templates. Real keys stay in local `*.env` files and are not committed. |
| `deploy/` | Deployment notes |
| `docs/` | Project notes |

## Quick start

Python 3 is required.

```bash
pip install -r requirements.txt
cp .env.example .env
```

Put your own OKX API credentials in `.env` or `accounts/<account>.env`. Templates are `.env.example` and `accounts/_example.env`.

```bash
python scripts/run_live_D.py
```

The chart listens on port `8767` by default. To package the Windows build:

```bash
python scripts/_pack_live_D.py --no-env --no-state --with-exe
```

Live orders require `CONFIRM_LIVE=yes`.

## Risk

Perpetual-swap trading uses leverage and can lose the entire margin. This project executes predefined rules. It is not investment advice. Backtest results are for research only.
