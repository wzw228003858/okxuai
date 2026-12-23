# B loss autopsy + strategy verdict — `binv_sidefix`

updated: 2026-09-23 04:22:49

Process: **(1) month loss why → (2) strategy keep/tune/evolve/kick/restructure → (3) lift together**. Do not gen from end-eq alone.

Rules: missing month ≠ dead_short; Aug long>0 + SYNC → **side_lag** (change side anchor, not trail).

## `sf_do10`  score=-954.0  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=387.9 aug=195.2 mar=— apr=—
- long jun=243 aug=45 mar=— apr=—
- worst `jun26`: 2026-06-16 -337/sl5/ent18, 2026-06-06 -273/sl3/ent32, 2026-06-28 -273/sl6/ent19
- worst `aug26`: 2026-08-02 -102/sl2/ent17, 2026-08-18 -70/sl5/ent16, 2026-08-07 -70/sl7/ent23
- **aug_fail_mode=`side_lag`** — ran Aug, long=45, SYNC with longs — prior/hour side lag (not dead_short)

## `sf_dop05`  score=-1006.3  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open_prior` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=371.7 aug=188.6 mar=— apr=—
- long jun=447 aug=131 mar=— apr=—
- worst `jun26`: 2026-06-16 -411/sl4/ent21, 2026-06-06 -205/sl2/ent34, 2026-06-10 -150/sl3/ent31
- worst `aug26`: 2026-08-18 -218/sl8/ent9, 2026-08-07 -150/sl6/ent28, 2026-08-19 -92/sl7/ent22
- **aug_fail_mode=`false_flip`** — ran Aug, long=131, mid-Aug SL wash — chase/flip noise

## `sf_hbtc5`  score=-1025.2  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_btc_ret` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=351.0 aug=196.1 mar=— apr=—
- long jun=222 aug=138 mar=— apr=—
- worst `jun26`: 2026-06-28 -185/sl6/ent19, 2026-06-16 -80/sl2/ent39, 2026-06-24 -79/sl1/ent25
- worst `aug26`: 2026-08-19 -87/sl4/ent35, 2026-08-23 -70/sl1/ent26, 2026-08-02 -65/sl2/ent18
- **aug_fail_mode=`false_flip`** — ran Aug, long=138, mid-Aug SL wash — chase/flip noise

## `sf_hbtc10`  score=-1320.2  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_btc_ret` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=227.0 aug=180.4 mar=— apr=—
- long jun=70 aug=31 mar=— apr=—
- worst `jun26`: 2026-06-28 -169/sl6/ent16, 2026-06-03 -157/sl3/ent38, 2026-06-16 -88/sl5/ent25
- worst `aug26`: 2026-08-02 -102/sl2/ent17, 2026-08-07 -79/sl5/ent19, 2026-08-23 -57/sl1/ent18
- **aug_fail_mode=`side_lag`** — ran Aug, long=31, SYNC with longs — prior/hour side lag (not dead_short)

## `sf_hgr_gf05`  score=-1919.3  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hour_red_short_or_green_long_losers` thr=? flip=True min_btc=0.005 cs=0 dsl=0
- eq jun=198.1 aug=— mar=— apr=—
- long jun=168 aug=— mar=— apr=—
- worst `jun26`: 2026-06-03 -118/sl4/ent33, 2026-06-05 -61/sl3/ent44, 2026-06-04 -56/sl3/ent62
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_ll_gf05`  score=-1919.7  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`long_losers_up` thr=0.0 flip=True min_btc=0.005 cs=0 dsl=0
- eq jun=197.9 aug=— mar=— apr=—
- long jun=230 aug=— mar=— apr=—
- worst `jun26`: 2026-06-09 -244/sl4/ent17, 2026-06-06 -170/sl2/ent28, 2026-06-03 -160/sl3/ent32
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_ll_gf05_cs2`  score=-1933.1  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`long_losers_up` thr=0.0 flip=True min_btc=0.005 cs=2 dsl=0
- eq jun=191.2 aug=— mar=— apr=—
- long jun=222 aug=— mar=— apr=—
- worst `jun26`: 2026-06-09 -221/sl4/ent17, 2026-06-06 -199/sl2/ent29, 2026-06-03 -156/sl3/ent31
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_ll_gf10`  score=-1955.2  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`long_losers_up` thr=0.0 flip=True min_btc=0.01 cs=0 dsl=0
- eq jun=180.1 aug=— mar=— apr=—
- long jun=196 aug=— mar=— apr=—
- worst `jun26`: 2026-06-06 -288/sl2/ent28, 2026-06-09 -202/sl4/ent17, 2026-06-03 -187/sl4/ent33
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_do05_cs2`  score=-1965.6  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=2 dsl=0
- eq jun=175.0 aug=— mar=— apr=—
- long jun=350 aug=— mar=— apr=—
- worst `jun26`: 2026-06-06 -236/sl3/ent31, 2026-06-10 -204/sl6/ent26, 2026-06-16 -168/sl5/ent16
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_hgr`  score=-1985.4  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hour_red_short_or_green_long_losers` thr=? flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=165.1 aug=— mar=— apr=—
- long jun=109 aug=— mar=— apr=—
- worst `jun26`: 2026-06-06 -95/sl3/ent25, 2026-06-03 -70/sl2/ent31, 2026-06-05 -68/sl3/ent44
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_do05`  score=-1989.6  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=162.9 aug=— mar=— apr=—
- long jun=331 aug=— mar=— apr=—
- worst `jun26`: 2026-06-10 -224/sl9/ent24, 2026-06-06 -208/sl3/ent32, 2026-06-01 -150/sl5/ent29
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `sf_ma5_gf05`  score=-2036.0  → **KICK**
- reason: Jun SYNC/ruin — Aug skipped by early-elim (not evidence of Aug dead_short)
- ran_months: `jun26`
- structure: mode=`ma5_slope_side` thr=? flip=True min_btc=0.005 cs=0 dsl=0
- eq jun=144.1 aug=— mar=— apr=—
- long jun=209 aug=— mar=— apr=—
- worst `jun26`: 2026-06-03 -195/sl3/ent47, 2026-06-06 -191/sl0/ent71, 2026-06-10 -79/sl0/ent56
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## Consensus aug_fail_mode = `side_lag`
- counted_ran_aug=4 skipped_aug=8 (skipped excluded from consensus)
- KEEP: —
- TUNE: —
- EVOLVE/RESTRUCTURE: ['sf_do10', 'sf_dop05', 'sf_hbtc5', 'sf_hbtc10', 'sf_hgr_gf05', 'sf_ll_gf05', 'sf_ll_gf05_cs2', 'sf_ll_gf10', 'sf_do05_cs2', 'sf_hgr', 'sf_do05']
- KICK: ['sf_ma5_gf05']

Next lift: **change side anchor** (BJ day-open→now / hour confirm / gated flip with thr) — **not** trail widen or more dsl. Survivors with Aug long>0 stay in family; fix lag.
