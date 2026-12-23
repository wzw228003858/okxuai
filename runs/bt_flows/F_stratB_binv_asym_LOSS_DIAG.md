# B loss autopsy + strategy verdict — `binv_asym`

updated: 2026-09-23 06:45:59

Process: **(1) month loss why → (2) strategy keep/tune/evolve/kick/restructure → (3) lift together**. Do not gen from end-eq alone.

Rules: missing month ≠ dead_short; Aug long>0 + SYNC → **side_lag** (change side anchor, not trail).

## `as_cal_j10_a03_cs2`  score=525.8  → **KEEP**
- reason: independent engine: both crash HELP, earn not COST
- ran_months: `jun26,aug26,mar26,apr26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=2 dsl=0
- eq jun=247.1 aug=484.2 mar=338.7 apr=822.4
- long jun=246 aug=362 mar=202 apr=316
- worst `jun26`: 2026-06-16 -292/sl4/ent19, 2026-06-06 -264/sl3/ent31, 2026-06-03 -137/sl3/ent37
- worst `aug26`: 2026-08-01 -135/sl5/ent27, 2026-08-24 -97/sl1/ent11, 2026-08-05 -92/sl4/ent18
- worst `mar26`: 2026-03-05 -100/sl0/ent18, 2026-03-07 -59/sl0/ent30, 2026-03-21 -54/sl1/ent13
- worst `apr26`: 2026-04-30 -238/sl3/ent15, 2026-04-20 -227/sl6/ent24, 2026-04-17 -141/sl4/ent27
- **aug_fail_mode=`ok`** — Aug HELP long=362

## `as_el03_hs10_cs2`  score=118.4  → **TUNE**
- reason: crash HELP but earn months not fully run — re-check mar/apr
- ran_months: `jun26,aug26,mar26`
- structure: mode=`hedge_day_open` thr=0.003 flip=False min_btc=0.0 cs=2 dsl=0
- eq jun=380.4 aug=484.2 mar=179.5 apr=—
- long jun=438 aug=362 mar=234 apr=—
- worst `jun26`: 2026-06-16 -292/sl4/ent16, 2026-06-19 -139/sl2/ent16, 2026-06-06 -132/sl2/ent40
- worst `aug26`: 2026-08-01 -135/sl5/ent27, 2026-08-24 -97/sl1/ent11, 2026-08-05 -92/sl4/ent18
- worst `mar26`: 2026-03-05 -101/sl0/ent18, 2026-03-09 -83/sl2/ent24, 2026-03-18 -55/sl4/ent9
- **aug_fail_mode=`ok`** — Aug HELP long=362

## `as_hl_es_cs2`  score=-269.0  → **TUNE**
- reason: crash HELP but earn months not fully run — re-check mar/apr
- ran_months: `jun26,aug26,mar26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=2 dsl=0
- eq jun=247.1 aug=403.0 mar=199.9 apr=—
- long jun=246 aug=156 mar=172 apr=—
- worst `jun26`: 2026-06-16 -292/sl4/ent19, 2026-06-06 -264/sl3/ent31, 2026-06-03 -137/sl3/ent37
- worst `aug26`: 2026-08-02 -111/sl2/ent17, 2026-08-07 -73/sl6/ent24, 2026-08-23 -52/sl0/ent12
- worst `mar26`: 2026-03-05 -152/sl3/ent17, 2026-03-07 -70/sl1/ent30, 2026-03-06 -56/sl2/ent21
- **aug_fail_mode=`ok`** — Aug HELP long=156

## `as_el05_hs10_cs2`  score=-732.1  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=2 dsl=0
- eq jun=332.8 aug=305.9 mar=— apr=—
- long jun=381 aug=278 mar=— apr=—
- worst `jun26`: 2026-06-16 -310/sl5/ent16, 2026-06-06 -273/sl3/ent31, 2026-06-10 -209/sl6/ent25
- worst `aug26`: 2026-08-23 -198/sl3/ent32, 2026-08-01 -133/sl5/ent27, 2026-08-03 -61/sl3/ent18
- **aug_fail_mode=`side_lag`** — ran Aug, long=278, SYNC with longs — prior/hour side lag (not dead_short)

## `as_do10`  score=-954.0  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=387.9 aug=195.2 mar=— apr=—
- long jun=243 aug=45 mar=— apr=—
- worst `jun26`: 2026-06-16 -337/sl5/ent18, 2026-06-06 -273/sl3/ent32, 2026-06-28 -273/sl6/ent19
- worst `aug26`: 2026-08-02 -102/sl2/ent17, 2026-08-18 -70/sl5/ent16, 2026-08-07 -70/sl7/ent23
- **aug_fail_mode=`side_lag`** — ran Aug, long=45, SYNC with longs — prior/hour side lag (not dead_short)

## `as_el03_hs10`  score=-1162.7  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.003 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=325.3 aug=167.4 mar=— apr=—
- long jun=407 aug=290 mar=— apr=—
- worst `jun26`: 2026-06-16 -271/sl5/ent16, 2026-06-25 -160/sl5/ent38, 2026-06-10 -141/sl7/ent25
- worst `aug26`: 2026-08-22 -554/sl21/ent38, 2026-08-18 -168/sl4/ent16, 2026-08-17 -168/sl4/ent10
- **aug_fail_mode=`false_flip`** — ran Aug, long=290, mid-Aug SL wash — chase/flip noise

## `as_do03`  score=-1261.5  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.003 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=264.5 aug=175.0 mar=— apr=—
- long jun=398 aug=176 mar=— apr=—
- worst `jun26`: 2026-06-16 -341/sl5/ent18, 2026-06-10 -244/sl7/ent25, 2026-06-30 -184/sl4/ent27
- worst `aug26`: 2026-08-03 -125/sl5/ent20, 2026-08-01 -94/sl5/ent25, 2026-08-18 -87/sl4/ent20
- **aug_fail_mode=`false_flip`** — ran Aug, long=176, mid-Aug SL wash — chase/flip noise

## `as_hl_es`  score=-1338.5  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=233.1 aug=170.3 mar=— apr=—
- long jun=238 aug=114 mar=— apr=—
- worst `jun26`: 2026-06-16 -264/sl5/ent20, 2026-06-06 -262/sl3/ent32, 2026-06-28 -174/sl7/ent21
- worst `aug26`: 2026-08-22 -154/sl15/ent32, 2026-08-02 -102/sl2/ent17, 2026-08-18 -75/sl5/ent16
- **aug_fail_mode=`false_flip`** — ran Aug, long=114, mid-Aug SL wash — chase/flip noise

## `as_cal_j10_a03`  score=-1347.0  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=233.1 aug=167.4 mar=— apr=—
- long jun=238 aug=290 mar=— apr=—
- worst `jun26`: 2026-06-16 -264/sl5/ent20, 2026-06-06 -262/sl3/ent32, 2026-06-28 -174/sl7/ent21
- worst `aug26`: 2026-08-22 -554/sl21/ent38, 2026-08-18 -168/sl4/ent16, 2026-08-17 -168/sl4/ent10
- **aug_fail_mode=`false_flip`** — ran Aug, long=290, mid-Aug SL wash — chase/flip noise

## `as_cal_j10_a05`  score=-1416.8  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.01 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=233.1 aug=144.1 mar=— apr=—
- long jun=238 aug=206 mar=— apr=—
- worst `jun26`: 2026-06-16 -264/sl5/ent20, 2026-06-06 -262/sl3/ent32, 2026-06-28 -174/sl7/ent21
- worst `aug26`: 2026-08-22 -337/sl19/ent37, 2026-08-18 -118/sl4/ent16, 2026-08-19 -96/sl4/ent33
- **aug_fail_mode=`false_flip`** — ran Aug, long=206, mid-Aug SL wash — chase/flip noise

## `as_el_hs`  score=-1428.5  → **EVOLVE**
- reason: Jun HELP / Aug SYNC with longs — side_lag (prior-day/hour anchor); change side anchor, not trail/dsl
- ran_months: `jun26,aug26`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=227.3 aug=144.1 mar=— apr=—
- long jun=362 aug=206 mar=— apr=—
- worst `jun26`: 2026-06-06 -240/sl3/ent32, 2026-06-10 -199/sl9/ent25, 2026-06-16 -163/sl4/ent16
- worst `aug26`: 2026-08-22 -337/sl19/ent37, 2026-08-18 -118/sl4/ent16, 2026-08-19 -96/sl4/ent33
- **aug_fail_mode=`false_flip`** — ran Aug, long=206, mid-Aug SL wash — chase/flip noise

## `as_do05`  score=-1989.6  → **EVOLVE**
- reason: Jun HELP but Aug not run (early-elim) — Aug inconclusive; do not label dead_short
- ran_months: `jun26`
- structure: mode=`hedge_day_open` thr=0.005 flip=False min_btc=0.0 cs=0 dsl=0
- eq jun=162.9 aug=— mar=— apr=—
- long jun=331 aug=— mar=— apr=—
- worst `jun26`: 2026-06-10 -224/sl9/ent24, 2026-06-06 -208/sl3/ent32, 2026-06-01 -150/sl5/ent29
- **aug_fail_mode=`skipped`** — Aug not run (early-elim) — exclude from Aug consensus

## Consensus aug_fail_mode = `false_flip`
- counted_ran_aug=8 skipped_aug=1 (skipped excluded from consensus)
- KEEP: ['as_cal_j10_a03_cs2']
- TUNE: ['as_el03_hs10_cs2', 'as_hl_es_cs2']
- EVOLVE/RESTRUCTURE: ['as_el05_hs10_cs2', 'as_do10', 'as_el03_hs10', 'as_do03', 'as_hl_es', 'as_cal_j10_a03', 'as_cal_j10_a05', 'as_el_hs', 'as_do05']
- KICK: —

Next lift: kick thr=0 chase flip; gated flip up + consec_sl — not trail widen.
