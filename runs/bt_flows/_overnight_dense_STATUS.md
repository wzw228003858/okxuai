# Overnight dense survive

## start 2026-09-15 06:32:53
workers=4

## plan
1. Wait lever ablation (`h*`) finish
2. Chase density from known survivor `r5_abs8` (`_bt_F_sl10_chase_precise1m_last1y.py`)
3. Soft-stack dense (`_bt_F_sl10_dense_softstack_precise1m_last1y.py`)
4. If survivors: +1 density step follow

## stop
Create `runs/bt_flows/_overnight_STOP` to halt.

## status file
This file + `_overnight_dense_loop.log`

## lever ablation done (2026-09-15 ~06:59)
survivors=0
- BEST near-miss: **h9_soft_stack** lasted to **2025-12-12** (vs base ~10-05), ent=924, sl%=9.6, eq~252 at death
- knobs: short_if_both_down + daily_sl_soft2 + tp_cool 0.5h
- others all died ~early Oct like base

Next: chase from abs8 + softstack (overnight restarted)

## start 2026-09-15 06:59:38
workers=4

## lever ablation
file=F_sl10_dense_lever_precise1m_eq500_last1y.json
survivors=0
- h5_bounce15: eq=281.22 ent=312 sl%=12.07 stop=2025-10-05 dd=75.65
- h0_base: eq=253.02 ent=308 sl%=12.19 stop=2025-10-05 dd=77.46
- h1_both_down: eq=252.17 ent=188 sl%=10.84 stop=2025-10-10 dd=77.49
- h9_soft_stack: eq=251.91 ent=924 sl%=9.63 stop=2025-12-12 dd=79.69
- h4_burst4_12h: eq=247.38 ent=294 sl%=12.13 stop=2025-10-05 dd=76.03
- h8_block_first10m: eq=240.33 ent=333 sl%=12.87 stop=2025-10-09 dd=77.99
- h11_abs06_worsen: eq=230.75 ent=300 sl%=12.36 stop=2025-10-06 dd=70.99
- h10_abs06_mid: eq=222.53 ent=316 sl%=12.41 stop=2025-10-06 dd=72.75

## wake 2026-09-15 07:03
- chase (`_bt_F_sl10_chase_precise1m_last1y.py`) running: 22 jobs / 4 workers
- leading workers ~2025-10-11..14, mtm still ~520–660 on several packs (no year-finish yet)
- next after chase: softstack → follow if survivors denser than abs8 (ent>281, eq≥200)
- stop file: absent

## wake 2026-09-15 07:33 (partial chase daily CSVs; JSON not written yet)
Year-finish eq≥200 so far (from `*_daily.csv`):
- **p_abs8_slots6**: eq=505.81 ent=337 ← denser + best eq among finishers
- **p_abs8_slots8**: eq=425.42 ent=360 ← densest finisher
- **p_abs8_mid**: eq=442.46 ent=308
- p_abs8_confirm: eq=347.20 ent=281 (abs8 baseline)

Early deaths / near-miss still writing. Chase still running → then softstack → follow.
stop file: absent

## chase from abs8 (done 07:56)
file=F_sl10_chase_precise1m_eq500_last1y.json
survivors=6 (eq≥200 year-finish; denser than abs8 except confirm)
- **p_abs8_slots6**: eq=505.81 ent=337 dd=65.9 ← best eq
- p_abs8_mid: eq=442.46 ent=308 dd=81.7
- **p_abs8_slots8**: eq=425.42 ent=360 dd=63.6 ← densest
- p_abs8_confirm: eq=347.20 ent=281 dd=78.5 (baseline)
- p_abs6: eq=263.91 ent=354 dd=82.7
- p_abs8_no_worsen: eq=242.94 ent=304 dd=82.3
Note: all still ≪ old paper ~1.1M; density win vs abs8 only.

## wake 2026-09-15 08:03
- softstack running (9 jobs / 4 workers) since 07:56; daily CSVs just started (~early Oct on lead packs)
- next: softstack finish → follow denser survivors if any
- stop file: absent

## dense softstack
file=F_sl10_dense_softstack_precise1m_eq500_last1y.json
survivors=0
- s7_abs07_sid1_worsen_top5_nomid: eq=274.3 ent=272 sl%=10.65 stop=2025-11-20 dd=76.18
- s3_sid0_tpcool_burst: eq=254.7 ent=198 sl%=10.4 stop=2025-10-10 dd=74.75
- s0_base: eq=253.02 ent=308 sl%=12.19 stop=2025-10-05 dd=77.46
- s8_cool_both0_soft2: eq=252.25 ent=583 sl%=11.85 stop=2025-11-13 dd=78.25
- s2_both0_tpcool_soft2: eq=251.91 ent=924 sl%=9.63 stop=2025-12-12 dd=79.69
- s1_both0_soft2: eq=251.42 ent=586 sl%=11.62 stop=2025-11-13 dd=77.45
- s5_abs06_both0_soft2_tpcool: eq=247.33 ent=716 sl%=9.98 stop=2025-11-20 dd=78.73
- s6_abs06_sid0_worsen_tpcool: eq=214.2 ent=580 sl%=10.15 stop=2025-11-13 dd=73.57

## BEST SURVIVOR
{
  "label": "p_abs8_slots6",
  "ov": {
    "day_flow_mode": "short_if_down",
    "day_flow_btc_thr": 0.01,
    "allow_mid_refill": false,
    "require_top_n_all_abs": true,
    "short_still_worsening": true,
    "tp_pullback_ladder": [
      0.0,
      0.01,
      0.015
    ],
    "profit_lock_frac": 0.1,
    "max_slots": 6,
    "daily_loss_frac": 0.1,
    "min_vol": 50000000.0,
    "min_abs_ret": 0.08
  },
  "equity_end": 505.81,
  "ret_pct": 1.16,
  "dd": 65.87,
  "n_enter": 337,
  "n_tp": 230,
  "n_sl": 38,
  "stopped_min_eq": false,
  "stopped_min_eq_day": null,
  "vs_old_pct": 0.0453,
  "blew": false
}

## overnight follow
file=F_sl10_overnight_follow_precise1m.json
survivors=4
- follow_abs_down: eq=586.51 ent=392 sl%=None stop=None dd=66.67
- follow_p_abs8_slots6: eq=505.81 ent=337 sl%=None stop=None dd=65.87
- follow_add_mid: eq=431.01 ent=383 sl%=None stop=None dd=72.27
- follow_slots_up: eq=425.42 ent=360 sl%=None stop=None dd=63.58

## end 2026-09-15 09:02:28
