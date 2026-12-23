# Grid parameter notes extracted from OKX Skills (2026-08-06)

## Source skills
- `okx-cex-bot` (Official) — create/monitor/stop contract_grid
- `trend-grid-bot` — trend-adaptive range + gridNum heuristics
- `btc-grid-buy-okb` — reference only (BTC/OKB flywheel; not used for XAU)

## Contract grid create (official)
```
okx bot grid create --instId <SWAP> --algoOrdType contract_grid \
  --minPx <px> --maxPx <px> --gridNum <n> \
  --direction long|short|neutral --lever <n> --sz <margin> \
  [--runType 1|2] [--slRatio <ratio>] [--basePos|--no-basePos]
```

Constraints from skill:
- `minPx` < last < `maxPx`
- `gridNum` 2–100
- `direction` required for contract_grid
- `tpTriggerPx`/`tpRatio` and `slTriggerPx`/`slRatio` mutually exclusive pairs
- `basePos` ignored for neutral

## NEUTRAL range heuristic (trend-grid-bot)
- Prefer BB/ATR-like bands; for our runner we use 7D high/low × 0.9 band
- Width 5%–15% preferred; clamp gridNum so step ≈ 0.25%–0.45%
- Score mid → direction=neutral (our default for friction)

## XAU runner defaults (this repo)
- instId: XAU-USDT-SWAP
- direction: neutral, lever: 2, slRatio: 0.1
- sz: min(100 USDT, 5% avail)
- runType: 1 (arithmetic)
