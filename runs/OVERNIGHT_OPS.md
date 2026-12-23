# Overnight ops — user mandate 2026-08-07

1. No overnight hard equity flatten
2. Always-on order book preferred
3. Both long and short enabled

Config: dense_mid/tight + channel_up/down (mild+steep); soft tradable; DXY bias OFF; wide OFF.
Monitor: scripts/profit_iterate.py every 3m via agent loop.
Trader: scripts/run_live_structure.py (live, poll 20s) — always run preflight (ctVal).
