# B loss autopsy — `binv_augfix` (PARTIAL, in-flight)

updated: 2026-09-22 23:32

Process: diagnose month losses first → then lift together.

## Early reads (completed / CSV present)

### `af_bsu0_nof` (block_short, flip=OFF)
- jun≈**617.8 HELP** — but 6/3 still −164 (ent34/sl3) short bleed
- aug=**313.1 SYNC**, **long=0** — worst 8/23 −111.5 → **dead_short**
- mar=428 FLAT — 3/7 −62 / 3/12 −60 (high ent, low sl → path/MTM not SL cascade)
- apr≈452

### `af_bsu05_nof`
- jun≈617.8 HELP (same shape)
- aug=**192** worse — 8/2 −103, 8/7 −89, 8/23 −62; still short-biased
- mar≈430 same 3/7·3/12

## Consensus so far

`aug_fail_mode ≈ dead_short` on pure nof: cured false-flip wash by never flipping → **recreated A's Aug long=0**.

## Next lift (together)

1. **Gated flip** thr≥0.5–1% + `min_btc` (need long on real 8/23)
2. Keep **consec_sl / dsl2** so thr=0 wash does not return
3. Do **not** stack more pure nof as the main Aug fix
