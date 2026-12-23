# Live ↔ old-path BT parity (2026-09-25)

Authority: `scripts/retest_live_6slot_anytime.py` do_fills (台账 long≈0).

## Aligned

| Rule | BT | Live (after fix) |
|------|----|------------------|
| flip gate | `shorts_blocked` = majors_up / sticky **only** | `_bt_shorts_blocked_majors_only` (cool excluded) |
| flip action | `_run_jobs([long])` then return; **no** `side=long` | `day_jobs=[long]`, skip `_day_flow_jobs`, tight→`major_flip_long_no_chase` |
| day_flow side | reclaim losers only + sticky thr | same; **removed** `_flatten_flow_side_mismatch` |
| reclaim | None→want; flip losers; set side | `_maybe_hedge_flip_reclaim` matched |
| tight | `try_enter` / majors_align | `_tight_block_entries` before fills |

## Intentional live extras (entry-only)

- `short_sl_board_cool` / `major_flat_short_cool` still block **short** picks via `_shorts_blocked_by_major` (BT gates cool inside try_enter). Not used for flip early-return.

## Residual (not wiring)

- Real exchange OCO/amend race & latency vs BT IntraBar path (still)
- Hour-open freeze: live may synth open from ticker last when 1H row missing
- Entry: live market last vs BT closed 1s→…→1m ladder (ENTRY_SLIP approximates)

## Aligned 2026-10-07 (BT → live)

- Default `exit_slip=SLIP` (15bp market; live `slOrdPx=-1`); `BT_EXIT_SLIP=0` for limit studies
- Soft exits (div/carry/shallow_mae/…) apply market adverse once on ret
- Fee term = taker×2 only (no double-count ENTRY_SLIP / exit_slip)
- Trail through-floor at causal last (mirror live market close)
- FundingBook synthetic hedge **off** by default (`BT_FUNDING_HEDGE=1` to restore)

## Top250 (aligned 2026-09-25)

Live F = BT: hour-open trailing 1H quote-vol Top250 (`board_rank_1h`), not ticker `volCcy24h`.

## Reconcile (`_live_bt_reconcile_flip05.py`) — fixed 2026-09-25

Engine: same `retest_live_6slot_anytime` + `IntraBarResolver(offline=False)` + A/C recommend stack.

| Was wrong | Old path | Now |
|-----------|----------|-----|
| `gates.max_abs_ret or 0.30` | recommend **0.0** = no upper band | `_gate_f` keeps 0.0 |
| `skip_major_up<=0 → 0.015` | recommend **0.0** either | removed; stack from recommend |
| default shadow mode `flip_long_up` | `hedge_day_open` | default hedge_day_open |
| (implicit) | no livebug short | `force_entry_short=False` |

Loop still: `--independent --books A,C` (cold day→asof, full old-path stack).
