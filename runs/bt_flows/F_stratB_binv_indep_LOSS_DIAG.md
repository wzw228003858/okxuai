# B loss autopsy + strategy verdict — `binv_indep`

updated: 2026-09-24 01:27:16

Process: **(1) month loss why → (2) strategy keep/tune/evolve/kick/restructure → (3) lift together**. Do not gen from end-eq alone.

Rules: missing month ≠ dead_short; Aug long>0 + SYNC → **side_lag** (change side anchor, not trail).

## `id_hb_count`  score=-3346.3  → **TUNE**
- reason: may24 WEAK then apr25 SYNC — lift cover / dump-day brakes
- ran_months: `may24,apr25`
- structure: mode=`hour_board_count` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=510.6 apr25=276.1 sep24=— feb24=—
- long may24=220 apr25=291 sep24=— feb24=—
- worst `may24`: 2024-05-06 -135/sl1/ent18, 2024-05-01 -123/sl1/ent35, 2024-05-09 -101/sl2/ent27
- worst `apr25`: 2025-04-14 -211/sl4/ent25, 2025-04-05 -89/sl1/ent15, 2025-04-06 -73/sl2/ent9
- **aug_fail_mode=`side_lag`** — may24 WEAK long=220 — under half AC cover (not full SYNC)

## `id_hb_keep`  score=-3460.3  → **TUNE**
- reason: may24 WEAK then apr25 SYNC — lift cover / dump-day brakes
- ran_months: `may24,apr25`
- structure: mode=`hour_board_count_keep` thr=? flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=590.3 apr25=191.2 sep24=— feb24=—
- long may24=350 apr25=145 sep24=— feb24=—
- worst `may24`: 2024-05-28 -183/sl3/ent20, 2024-05-31 -162/sl1/ent12, 2024-05-01 -155/sl1/ent26
- worst `apr25`: 2025-04-14 -123/sl4/ent21, 2025-04-06 -112/sl3/ent9, 2025-04-03 -98/sl3/ent40
- **aug_fail_mode=`side_lag`** — may24 WEAK long=350 — under half AC cover (not full SYNC)

## `id_both_h`  score=-4532.1  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`both_sides_hour` thr=? flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=415.4 apr25=— sep24=— feb24=—
- long may24=202 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -208/sl8/ent11, 2024-05-09 -178/sl3/ent12, 2024-05-10 -114/sl3/ent5
- **aug_fail_mode=`side_lag`** — may24 SYNC long=202 — wrong side / lag on 合亏月

## `id_hbtc0`  score=-4609.1  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_btc_ret` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=376.9 apr25=— sep24=— feb24=—
- long may24=445 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-09 -189/sl4/ent22, 2024-05-06 -145/sl0/ent22, 2024-05-31 -129/sl2/ent18
- **aug_fail_mode=`side_lag`** — may24 SYNC long=445 — wrong side / lag on 合亏月

## `id_both`  score=-4801.6  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`both_sides` thr=? flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=280.7 apr25=— sep24=— feb24=—
- long may24=191 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -214/sl8/ent11, 2024-05-09 -155/sl2/ent14, 2024-05-10 -145/sl3/ent7
- **aug_fail_mode=`side_lag`** — may24 SYNC long=191 — wrong side / lag on 合亏月

## `id_hgr`  score=-4827.4  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_red_short_or_green_long_losers` thr=? flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=267.8 apr25=— sep24=— feb24=—
- long may24=130 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-01 -136/sl2/ent27, 2024-05-19 -61/sl1/ent10, 2024-05-28 -56/sl2/ent10
- **aug_fail_mode=`side_lag`** — may24 SYNC long=130 — wrong side / lag on 合亏月

## `id_hgr_cs2`  score=-4881.2  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_red_short_or_green_long_losers` thr=? flip=False min_btc=0.0 cs=2 dsl=2
- eq may24=240.9 apr25=— sep24=— feb24=—
- long may24=122 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-01 -136/sl2/ent19, 2024-05-19 -58/sl1/ent10, 2024-05-28 -52/sl2/ent9
- **aug_fail_mode=`side_lag`** — may24 SYNC long=122 — wrong side / lag on 合亏月

## `id_hbtc5`  score=-4972.0  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`hour_btc_ret` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=195.5 apr25=— sep24=— feb24=—
- long may24=83 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-09 -99/sl3/ent14, 2024-05-01 -87/sl1/ent26, 2024-05-03 -48/sl1/ent10
- **aug_fail_mode=`side_lag`** — may24 SYNC long=83 — wrong side / lag on 合亏月

## `id_ma5`  score=-4978.7  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`ma5_slope_side` thr=? flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=192.1 apr25=— sep24=— feb24=—
- long may24=52 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-09 -125/sl3/ent13, 2024-05-17 -70/sl3/ent9, 2024-05-01 -66/sl0/ent22
- **aug_fail_mode=`side_lag`** — may24 SYNC long=52 — wrong side / lag on 合亏月

## `id_ll_up_cs2`  score=-5011.1  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`long_losers_up` thr=? flip=False min_btc=0.0 cs=2 dsl=2
- eq may24=175.9 apr25=— sep24=— feb24=—
- long may24=61 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -79/sl1/ent8, 2024-05-01 -66/sl0/ent22, 2024-05-06 -53/sl2/ent6
- **aug_fail_mode=`side_lag`** — may24 SYNC long=61 — wrong side / lag on 合亏月

## `id_ll_up`  score=-5053.5  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`long_losers_up` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=154.8 apr25=— sep24=— feb24=—
- long may24=20 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -114/sl3/ent0, 2024-05-01 -66/sl0/ent22, 2024-05-10 -52/sl0/ent4
- **aug_fail_mode=`side_lag`** — may24 SYNC long=20 — wrong side / lag on 合亏月

## `id_ll_both`  score=-5053.5  → **EVOLVE**
- reason: may24 SYNC with longs — wrong side / lag on 合亏月; change side anchor
- ran_months: `may24`
- structure: mode=`long_losers_both_up` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq may24=154.8 apr25=— sep24=— feb24=—
- long may24=20 apr25=— sep24=— feb24=—
- worst `may24`: 2024-05-08 -114/sl3/ent0, 2024-05-01 -66/sl0/ent22, 2024-05-10 -52/sl0/ent4
- **aug_fail_mode=`side_lag`** — may24 SYNC long=20 — wrong side / lag on 合亏月

## Consensus aug_fail_mode = `side_lag`
- counted_ran_aug=12 skipped_aug=0 (skipped excluded from consensus)
- KEEP: —
- TUNE: ['id_hb_count', 'id_hb_keep']
- EVOLVE/RESTRUCTURE: ['id_both_h', 'id_hbtc0', 'id_both', 'id_hgr', 'id_hgr_cs2', 'id_hbtc5', 'id_ma5', 'id_ll_up_cs2', 'id_ll_up', 'id_ll_both']
- KICK: —

Next lift: **change side anchor** (BJ day-open→now / hour confirm / gated flip with thr) — **not** trail widen or more dsl. Survivors with Aug long>0 stay in family; fix lag.
