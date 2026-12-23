# B loss autopsy + strategy verdict — `binv_g1`

updated: 2026-09-23 03:06:09

Process: **(1) month loss why → (2) strategy keep/tune/evolve/kick/restructure → (3) lift together**. Do not gen from end-eq alone.

Rules: missing month ≠ dead_short; Aug long>0 + SYNC → **side_lag** (change side anchor, not trail).

## `g1_id_ll_d2_cs2_a9g20`  score=-410.3  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`long_losers_up` thr=0.0 flip=False min_btc=0.0 cs=2 dsl=2
- eq jun=654.5 aug=198.8 mar=— apr=—
- long jun=145 aug=177 mar=— apr=—
- worst `jun26`: 2026-06-03 -158/sl2/ent22, 2026-06-25 -149/sl1/ent19, 2026-06-18 -119/sl3/ent12
- worst `aug26`: 2026-08-18 -100/sl3/ent3, 2026-08-23 -97/sl1/ent18, 2026-08-16 -82/sl2/ent9
- **aug_fail_mode=`false_flip`** — ran Aug, long=177, mid-Aug SL wash — chase/flip noise

## `g1_id_hb_a7g15`  score=-960.9  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_board_count` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=302.0 aug=250.2 mar=— apr=—
- long jun=213 aug=206 mar=— apr=—
- worst `jun26`: 2026-06-01 -181/sl7/ent161, 2026-06-03 -88/sl3/ent98, 2026-06-04 -31/sl6/ent43
- worst `aug26`: 2026-08-07 -108/sl3/ent140, 2026-08-02 -90/sl0/ent83, 2026-08-01 -55/sl4/ent26
- **aug_fail_mode=`side_lag`** — ran Aug, long=206, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_hgr_d2_cs2_a9g20`  score=-972.4  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_red_short_or_green_long_losers` thr=0.0 flip=False min_btc=0.0 cs=2 dsl=2
- eq jun=224.1 aug=298.3 mar=— apr=—
- long jun=127 aug=118 mar=— apr=—
- worst `jun26`: 2026-06-03 -115/sl2/ent30, 2026-06-14 -65/sl2/ent5, 2026-06-12 -64/sl0/ent6
- worst `aug26`: 2026-08-07 -109/sl4/ent7, 2026-08-04 -73/sl1/ent28, 2026-08-02 -73/sl1/ent17
- **aug_fail_mode=`side_lag`** — ran Aug, long=118, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_ll_d2_a5g10`  score=-1096.9  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`long_losers_up` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=2
- eq jun=341.6 aug=178.4 mar=— apr=—
- long jun=162 aug=170 mar=— apr=—
- worst `jun26`: 2026-06-03 -173/sl2/ent22, 2026-06-18 -150/sl3/ent11, 2026-06-06 -137/sl0/ent25
- worst `aug26`: 2026-08-18 -81/sl3/ent2, 2026-08-03 -80/sl2/ent3, 2026-08-23 -70/sl1/ent18
- **aug_fail_mode=`false_flip`** — ran Aug, long=170, mid-Aug SL wash — chase/flip noise

## `g1_id_ll_a7g15`  score=-1103.8  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`long_losers_up` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=348.0 aug=171.9 mar=— apr=—
- long jun=155 aug=165 mar=— apr=—
- worst `jun26`: 2026-06-09 -258/sl4/ent17, 2026-06-06 -176/sl0/ent21, 2026-06-03 -164/sl3/ent34
- worst `aug26`: 2026-08-03 -103/sl5/ent11, 2026-08-08 -73/sl4/ent6, 2026-08-18 -49/sl6/ent8
- **aug_fail_mode=`side_lag`** — ran Aug, long=165, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_hgr_d2_a5g10`  score=-1160.3  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_red_short_or_green_long_losers` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=2
- eq jun=280.6 aug=198.0 mar=— apr=—
- long jun=104 aug=63 mar=— apr=—
- worst `jun26`: 2026-06-05 -73/sl2/ent28, 2026-06-03 -71/sl2/ent29, 2026-06-06 -53/sl1/ent26
- worst `aug26`: 2026-08-07 -100/sl4/ent9, 2026-08-03 -80/sl2/ent10, 2026-08-02 -67/sl1/ent18
- **aug_fail_mode=`side_lag`** — ran Aug, long=63, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_hb_d2_cs2_a9g20`  score=-1239.3  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_board_count` thr=0.0 flip=False min_btc=0.0 cs=2 dsl=2
- eq jun=212.9 aug=216.8 mar=— apr=—
- long jun=309 aug=293 mar=— apr=—
- worst `jun26`: 2026-06-18 -232/sl4/ent114, 2026-06-04 -127/sl3/ent32, 2026-06-10 -126/sl2/ent17
- worst `aug26`: 2026-08-09 -227/sl1/ent268, 2026-08-08 -128/sl2/ent46, 2026-08-02 -64/sl0/ent85
- **aug_fail_mode=`side_lag`** — ran Aug, long=293, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_hbk_d2_a5g10`  score=-1239.6  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_board_count_keep` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=2
- eq jun=226.4 aug=207.7 mar=— apr=—
- long jun=455 aug=144 mar=— apr=—
- worst `jun26`: 2026-06-04 -145/sl3/ent25, 2026-06-09 -101/sl3/ent42, 2026-06-06 -85/sl2/ent26
- worst `aug26`: 2026-08-03 -79/sl3/ent3, 2026-08-07 -57/sl2/ent14, 2026-08-09 -45/sl2/ent18
- **aug_fail_mode=`side_lag`** — ran Aug, long=144, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_hbk_d2_cs2_a9g20`  score=-1378.2  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hour_board_count_keep` thr=0.0 flip=False min_btc=0.0 cs=2 dsl=2
- eq jun=224.2 aug=163.0 mar=— apr=—
- long jun=287 aug=331 mar=— apr=—
- worst `jun26`: 2026-06-04 -130/sl3/ent25, 2026-06-09 -121/sl4/ent37, 2026-06-06 -89/sl2/ent29
- worst `aug26`: 2026-08-12 -101/sl2/ent17, 2026-08-08 -100/sl2/ent20, 2026-08-23 -97/sl2/ent15
- **aug_fail_mode=`side_lag`** — ran Aug, long=331, SYNC with longs — prior/hour side lag (not dead_short)

## `g1_id_hgr_a7g15`  score=-1919.2  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hour_red_short_or_green_long_losers` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=198.1 aug=— mar=— apr=—
- long jun=119 aug=— mar=— apr=—
- worst `jun26`: 2026-06-03 -99/sl3/ent32, 2026-06-06 -60/sl2/ent22, 2026-06-14 -57/sl4/ent13
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `g1_id_hbk_a7g15`  score=-1961.3  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hour_board_count_keep` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=177.1 aug=— mar=— apr=—
- long jun=547 aug=— mar=— apr=—
- worst `jun26`: 2026-06-06 -146/sl2/ent44, 2026-06-16 -145/sl2/ent28, 2026-06-09 -140/sl6/ent34
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## `g1_id_hb_d2_a5g10`  score=-2012.8  → **KICK**
- reason: Jun SYNC/ruin — Aug skipped by early-elim (not evidence of Aug dead_short)
- ran_months: `jun26`
- structure: mode=`hour_board_count` thr=0.0 flip=False min_btc=0.0 cs=0 dsl=2
- eq jun=151.8 aug=— mar=— apr=—
- long jun=271 aug=— mar=— apr=—
- worst `jun26`: 2026-06-09 -262/sl2/ent216, 2026-06-04 -128/sl2/ent23, 2026-06-06 -81/sl2/ent26
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## Consensus aug_fail_mode = `side_lag`
- counted_ran_aug=9 skipped_aug=3 (skipped excluded from consensus)
- KEEP: —
- TUNE: —
- EVOLVE/RESTRUCTURE: ['g1_id_ll_d2_cs2_a9g20', 'g1_id_hb_a7g15', 'g1_id_hgr_d2_cs2_a9g20', 'g1_id_ll_d2_a5g10', 'g1_id_ll_a7g15', 'g1_id_hgr_d2_a5g10', 'g1_id_hb_d2_cs2_a9g20', 'g1_id_hbk_d2_a5g10', 'g1_id_hbk_d2_cs2_a9g20', 'g1_id_hgr_a7g15', 'g1_id_hbk_a7g15']
- KICK: ['g1_id_hb_d2_a5g10']

Next lift: **change side anchor** (BJ day-open→now / hour confirm / gated flip with thr) — **not** trail widen or more dsl. Survivors with Aug long>0 stay in family; fix lag.
