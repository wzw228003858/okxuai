# Overnight autonomous optimization status
# Updated as rounds finish.

## Goal
F_sl10 last1y compound seed500, precise cascade→1m for real claims.
Coarse 1H used only to dig direction.

## Done
- Loss days: BTC+ETH both-up → ~96% strategy loss (short-only bleed).
- Param tweaks / early struct: all died under precise1m.
- Coarse R3: flip_long worse; block_both survives longer; 0 survivors.
- Coarse R4: still 0 survivors; **r4_sid1_combo lived to 2026-08-30 @eq~96** (near miss).
  Direction: short_if_down (only short after BTC down day) + top5 + worsen + ladder + plock.

## In progress
- Coarse R5: tighten around sid1_combo (lever/slots/thr/both_down/ultra_def).
- If any survivor → precise1m confirm.
- If none → R6 further structural (hour filters, size cuts, etc.).

## Rules
- min_eq stop 100; no DD stop for screens
- compound only; full universe
- coarse ≠ live truth

## R5
survivors=0 labels=[]
best=r5_abs8 stop=None

## R6
survivors=0 best=r6_sid02_s3_l3_plock

## Precise smoke on near-misses
see follow json

## Dense anti-SL
best=g10_struct_llu eq=197.32 survivors=0

## Chase precise (F_sl10_chase_precise1m_eq500_last1y)
old_target≈1,116,458
survivors=6
best=p_abs8_slots6 eq=505.81
