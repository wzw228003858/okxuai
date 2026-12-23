# B strategy verdict — `binv_augfix` PARTIAL

updated: 2026-09-22 23:36

Process: month-loss why → strategy KEEP/TUNE/EVOLVE/RESTRUCTURE/KICK → lift together.

## Judgments so far

| tag | structure | evidence | verdict |
|-----|-----------|----------|---------|
| `af_bsu0_nof` | `block_short_up` thr=0, flip=OFF | Jun≈618 HELP; Aug=313 long=0; 8/23−111 | **EVOLVE** — keep bsu skeleton, add gated flip |
| `af_bsu05_nof` | bsu thr=0.5%, flip=OFF | Aug=172 long=0 worse; mid-Aug short bleed | **KICK** as Aug primary (pure nof) |
| `af_bsu03_nof_d2` / `*_nof_cs*` | nof + dsl/cs | (in flight) | default **KICK/EVOLVE** same as nof family if Aug long=0 |
| `af_flip05_min5` 等 | gated flip | waiting | prefer **TUNE/EVOLVE**; never regress to thr=0 |
| `af_rec_nof_flat` / `af_band_wt_strict` | hedge, flip=OFF | waiting | if Aug long=0 → **RESTRUCTURE** |

## Lift plan (together)

1. **KICK** pure-nof as Aug solution family
2. **EVOLVE** bsu → `block_short` + `major_up_flip_long` with thr/min ≥0.5%
3. **TUNE** gated-flip thr/min + consec_sl after those jobs finish
4. Do not trail-widen or thr=0 flip again
