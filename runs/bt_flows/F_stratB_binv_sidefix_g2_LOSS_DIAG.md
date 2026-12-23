# B loss autopsy + strategy verdict — `binv_sidefix_g2`

updated: 2026-09-24 03:14:44

Process: **(1) month loss why → (2) strategy keep/tune/evolve/kick/restructure → (3) lift together**. Do not gen from end-eq alone.

Rules: missing month ≠ dead_short; Aug long>0 + SYNC → **side_lag** (change side anchor, not trail).

## `sf_do05`  score=-2955.7  → **TUNE**
- reason: may24 WEAK then apr25 SYNC — lift cover / dump-day brakes
- ran_months: `may24,apr25`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=555.7 apr25=455.6 sep24=— feb24=—
- long may24=190 apr25=113 sep24=— feb24=—
- worst `may24`: 2024-05-09 -135/sl3/ent13, 2024-05-10 -96/sl1/ent17, 2024-05-19 -89/sl1/ent3
- worst `apr25`: 2025-04-07 -192/sl16/ent37, 2025-04-06 -134/sl3/ent6, 2025-04-14 -110/sl4/ent10
- **aug_fail_mode=`side_lag`** — may24 WEAK long=190 — under half AC cover (not full SYNC)

## `sf_do05_cs2`  score=-4559.4  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=2 dsl=0
- eq may24=401.8 apr25=— sep24=— feb24=—
- long may24=191 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-22 -94/sl2/ent10, 2024-05-09 -88/sl2/ent17, 2024-05-19 -88/sl1/ent3
- **aug_fail_mode=`side_lag`** — may24 SYNC long=191 — wrong side / lag on 合亏月

## `sf_ll_gf05`  score=-4586.9  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`long_losers_up` thr=0.0 flip=True min_btc=0.005 cs=0 dsl=0
- eq may24=388.1 apr25=— sep24=— feb24=—
- long may24=48 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -127/sl3/ent0, 2024-05-01 -66/sl0/ent22, 2024-05-10 -45/sl0/ent6
- **aug_fail_mode=`side_lag`** — may24 SYNC long=48 — wrong side / lag on 合亏月

## `sf_hgr`  score=-4796.8  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_red_short_or_green_long_losers` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=283.1 apr25=— sep24=— feb24=—
- long may24=85 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-01 -155/sl2/ent28, 2024-05-19 -42/sl0/ent10, 2024-05-22 -41/sl0/ent18
- **aug_fail_mode=`side_lag`** — may24 SYNC long=85 — wrong side / lag on 合亏月

## `sf_dop05`  score=-4894.1  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hedge_day_open_prior` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=234.5 apr25=— sep24=— feb24=—
- long may24=267 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-06 -130/sl1/ent18, 2024-05-09 -129/sl3/ent13, 2024-05-28 -107/sl5/ent12
- **aug_fail_mode=`side_lag`** — may24 SYNC long=267 — wrong side / lag on 合亏月

## `sf_hbtc5`  score=-4894.9  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_btc_ret` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=234.0 apr25=— sep24=— feb24=—
- long may24=84 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-01 -88/sl1/ent26, 2024-05-09 -87/sl3/ent14, 2024-05-06 -48/sl1/ent16
- **aug_fail_mode=`side_lag`** — may24 SYNC long=84 — wrong side / lag on 合亏月

## `sf_hgr_gf05`  score=-4904.6  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_red_short_or_green_long_losers` thr=? flip=True min_btc=0.005 cs=0 dsl=0
- eq may24=229.2 apr25=— sep24=— feb24=—
- long may24=138 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-01 -155/sl2/ent28, 2024-05-19 -69/sl1/ent10, 2024-05-13 -49/sl1/ent14
- **aug_fail_mode=`side_lag`** — may24 SYNC long=138 — wrong side / lag on 合亏月

## `sf_hbtc10`  score=-4990.1  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_btc_ret` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=186.4 apr25=— sep24=— feb24=—
- long may24=60 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-02 -85/sl2/ent15, 2024-05-09 -79/sl2/ent11, 2024-05-22 -77/sl0/ent16
- **aug_fail_mode=`side_lag`** — may24 SYNC long=60 — wrong side / lag on 合亏月

## `sf_ma5_gf05`  score=-4991.1  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`ma5_slope_side` thr=? flip=True min_btc=0.005 cs=0 dsl=0
- eq may24=186.0 apr25=— sep24=— feb24=—
- long may24=64 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-09 -122/sl3/ent15, 2024-05-17 -80/sl3/ent10, 2024-05-01 -66/sl0/ent22
- **aug_fail_mode=`side_lag`** — may24 SYNC long=64 — wrong side / lag on 合亏月

## `sf_ll_gf05_cs2`  score=-5016.6  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`long_losers_up` thr=0.0 flip=True min_btc=0.005 cs=2 dsl=0
- eq may24=173.2 apr25=— sep24=— feb24=—
- long may24=76 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -133/sl2/ent0, 2024-05-01 -66/sl0/ent22, 2024-05-19 -39/sl2/ent1
- **aug_fail_mode=`side_lag`** — may24 SYNC long=76 — wrong side / lag on 合亏月

## `sf_ll_gf10`  score=-5018.0  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`long_losers_up` thr=0.0 flip=True min_btc=0.01 cs=0 dsl=0
- eq may24=172.5 apr25=— sep24=— feb24=—
- long may24=28 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -124/sl3/ent0, 2024-05-01 -66/sl0/ent22, 2024-05-13 -58/sl4/ent1
- **aug_fail_mode=`side_lag`** — may24 SYNC long=28 — wrong side / lag on 合亏月

## `sf_do10`  score=-5061.4  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=150.8 apr25=— sep24=— feb24=—
- long may24=55 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-06 -107/sl1/ent10, 2024-05-09 -89/sl3/ent13, 2024-05-10 -76/sl2/ent17
- **aug_fail_mode=`side_lag`** — may24 SYNC long=55 — wrong side / lag on 合亏月

## Consensus aug_fail_mode = `side_lag`
- counted_ran_aug=12 skipped_aug=0 (skipped excluded from consensus)
- KEEP: —
- TUNE: ['sf_do05']
- EVOLVE/RESTRUCTURE: ['sf_do05_cs2', 'sf_ll_gf05', 'sf_hgr', 'sf_dop05', 'sf_hbtc5', 'sf_hgr_gf05', 'sf_hbtc10', 'sf_ma5_gf05', 'sf_ll_gf05_cs2', 'sf_ll_gf10', 'sf_do10']
- KICK: —

Next lift: **change side anchor** (BJ day-open→now / hour confirm / gated flip with thr) — **not** trail widen or more dsl. Survivors with Aug long>0 stay in family; fix lag.
