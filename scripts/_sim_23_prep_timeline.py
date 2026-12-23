# -*- coding: utf-8 -*-
"""Simulate 23:00 under current settings, reusing actual 23:00 wall durations.

Source: live_board_D.log 2026-10-10 22:54–23:03.
Current: stage T−210; no post-hour div_entry re-warm; reuse pre-hour pack.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
OPEN = datetime(2026, 10, 10, 23, 0, 0, tzinfo=BJ)
T59 = OPEN - timedelta(seconds=1)
STAGE_LEAD = 210.0  # board_stage_pre_sec default now

# Actual durations from 23:00 live log (reuse)
ACT = {
    "thin1h_sec": 3.73,
    "blag_sec": 32.03,
    "div_warm_t6_sec": 144.55,
    "div_warm_t6_end": datetime(2026, 10, 10, 22, 56, 41, 162000, tzinfo=BJ),
    "stage_sec": 142.77,  # wall under T-150 that night
    "vols_sec": 103.98,
    # Observed old-path wall times (T-150 + post-hour re-warm)
    "old_stage_done": datetime(2026, 10, 10, 22, 59, 53, 67000, tzinfo=BJ),
    "old_t59_late_ms": 2799,
    "old_t59_win": datetime(2026, 10, 10, 23, 0, 16, 454000, tzinfo=BJ),
    "old_snap_done": datetime(2026, 10, 10, 23, 0, 29, 786000, tzinfo=BJ),
    "old_thin_picks": datetime(2026, 10, 10, 23, 0, 30, 696000, tzinfo=BJ),
    "old_div_warm_post_sec": 101.13,
    "old_leader_warm_sec": 100.04,
    "old_first_sim": datetime(2026, 10, 10, 23, 2, 48, 247000, tzinfo=BJ),
    # After boundary win: preinstall+thin pack (from that night once t59 landed)
    "preinstall_after_win_sec": 4.1,  # 23:00:16 win → 23:00:20 freeze
    "snap_or_promote_sec": 0.05,  # preinstall fire path (not full 28s snap)
    "thin_pack_sec": 0.01,
    "sync_filter_sec": 0.5,
    "plan_sec": 0.2,
    "first_order_sec": 0.1,
    # Healthy t59 HTTP (Oct 8 samples ~0.5–0.7s); 23:00 was 14s outlier
    "t59_http_healthy_sec": 0.55,
    "t59_http_actual_sec": 14.1,  # that night elapsed_ms≈14098
}


def _fmt(dt: datetime) -> str:
    return dt.strftime("%H:%M:%S.%f")[:-3]


def _vs_open(dt: datetime) -> str:
    return f"{(dt - OPEN).total_seconds():+.1f}s"


def main() -> None:
    a = ACT
    print("===== settings =====")
    print(f"  stage lead          T-{STAGE_LEAD:.0f}")
    print(f"  post-hour div warm  OFF (reuse pre-hour)")
    print(f"  coins (BT/live 23)  long STRK + long HYPE")

    print("\n===== reused durations from that 23:00 =====")
    print(f"  stage wall          {a['stage_sec']:.2f}s")
    print(f"  div warm T-6        {a['div_warm_t6_sec']:.2f}s  end={_fmt(a['div_warm_t6_end'])}")
    print(f"  t59 HTTP that night {a['t59_http_actual_sec']:.1f}s  (healthy≈{a['t59_http_healthy_sec']:.2f}s)")

    print("\n===== OLD (what happened: T-150 + post-hour re-warm) =====")
    old_stage_start = a["old_stage_done"] - timedelta(seconds=a["stage_sec"])
    print(f"  stage  {_fmt(old_stage_start)} → {_fmt(a['old_stage_done'])}  "
          f"slack_vs_t59={(T59 - a['old_stage_done']).total_seconds():+.1f}s")
    print(f"  t59 late_ms={a['old_t59_late_ms']}  win={_fmt(a['old_t59_win'])}")
    print(f"  snap     {_fmt(a['old_snap_done'])}  {_vs_open(a['old_snap_done'])}")
    print(f"  first SIM {_fmt(a['old_first_sim'])}  {_vs_open(a['old_first_sim'])}")

    # NEW schedule with T-210 + same stage wall
    stage_start = OPEN - timedelta(seconds=STAGE_LEAD)
    stage_done = stage_start + timedelta(seconds=a["stage_sec"])
    slack_t59 = (T59 - stage_done).total_seconds()

    print("\n===== NEW (T-210 + no post-hour re-warm) =====")
    print(f"  stage start {_fmt(stage_start)}  (T-{STAGE_LEAD:.0f})")
    print(f"  stage done  {_fmt(stage_done)}  "
          f"slack_vs_t59={slack_t59:+.1f}s  "
          f"{'PASS' if slack_t59 >= 0 else 'FAIL'}")
    print(f"  pre-hour warm ready {_fmt(a['div_warm_t6_end'])}  "
          f"{'PASS' if a['div_warm_t6_end'] <= OPEN else 'FAIL'}")

    # Path A: stage early → t59 on time → preinstall fire (no full snap)
    t59_send = T59  # late_ms≈0
    t59_win_ok = t59_send + timedelta(seconds=a["t59_http_healthy_sec"])
    preinstall_ok = t59_win_ok + timedelta(seconds=a["preinstall_after_win_sec"])
    # promote/preinstall fire ~instant; thin may already be packing in bg
    picks_ok = max(preinstall_ok, stage_done) + timedelta(seconds=a["thin_pack_sec"])
    # div: reuse pre-hour or cache sync
    fire_ok = picks_ok + timedelta(
        seconds=a["sync_filter_sec"] + a["plan_sec"] + a["first_order_sec"]
    )

    print("\n  — if t59 HTTP healthy (≈0.55s), preinstall fire —")
    print(f"    t59 send/win   {_fmt(t59_send)} / {_fmt(t59_win_ok)}")
    print(f"    preinstall     {_fmt(preinstall_ok)}  {_vs_open(preinstall_ok)}")
    print(f"    picks+div+fire {_fmt(fire_ok)}  {_vs_open(fire_ok)}")

    # Path B: same bad 14s t59 HTTP as that night, but stage no longer blocks wake
    t59_win_bad = t59_send + timedelta(seconds=a["t59_http_actual_sec"])
    # +6s deadline → miss mark, then late win overwrites; snap may still start
    miss_at = OPEN + timedelta(seconds=6)
    # With preinstall from late win: freeze ~win+4s; avoid full 28s snap if promote works
    preinstall_bad = t59_win_bad + timedelta(seconds=a["preinstall_after_win_sec"])
    fire_bad_pre = preinstall_bad + timedelta(
        seconds=a["thin_pack_sec"]
        + a["sync_filter_sec"]
        + a["plan_sec"]
        + a["first_order_sec"]
    )
    # Worst: still fall into full snap like that night (+29.8 from open)
    snap_bad = OPEN + timedelta(seconds=29.8)
    fire_bad_snap = snap_bad + timedelta(
        seconds=a["sync_filter_sec"] + a["plan_sec"] + a["first_order_sec"]
    )

    print("\n  — if t59 HTTP still 14s like that night —")
    print(f"    miss mark @+6s  {_fmt(miss_at)}  (threads still in flight)")
    print(f"    t59 late win    {_fmt(t59_win_bad)}  {_vs_open(t59_win_bad)}")
    print(f"    fire via preinstall {_fmt(fire_bad_pre)}  {_vs_open(fire_bad_pre)}")
    print(f"    fire via full snap  {_fmt(fire_bad_snap)}  {_vs_open(fire_bad_snap)}")

    print("\n===== verdict =====")
    print(
        f"  vs old first SIM +168s: "
        f"healthy path {_vs_open(fire_ok)} "
        f"(earlier by {(a['old_first_sim'] - fire_ok).total_seconds():.0f}s)"
    )
    print(
        f"  stage slack: old T-150 → {(T59 - a['old_stage_done']).total_seconds():+.1f}s; "
        f"new T-210 → {slack_t59:+.1f}s"
    )
    print(
        "  residual risk: t59/h00 HTTP RTT (parallel). "
        "T-210 only clears stage blocking the wake; "
        "14s ticker still delays open px / preinstall."
    )


if __name__ == "__main__":
    main()

