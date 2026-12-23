#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-shot: purify recommend A/C; write remove manifest into latest settings_backup_*."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BAK = sorted((ROOT / "runs" / "bt_flows").glob("settings_backup_*"))[-1]
print("backup", BAK)

TOP_DROP = {
    "chosen",
    "equity0",
    "max_hold_sec",
    "day_flow_btc_thr_short",
    "daily_sl_cap",
    "major_up_sticky_day",
    "major_flip_long_min_btc",
    "flat_all_bj_open",
    "div_keep_when_loose",
    "walk_down_fill",
    "entry_block_last_require_live",
    "cool",
    "cool_enabled",
    "funding_filter",
    "funding_filter_enabled",
    "deny_skip",
    "deny_skip_enabled",
    "min_list_age",
    "min_list_age_days",
    "daily_loss_melt",
    "daily_loss_enabled",
    "daily_loss_frac",
    "board_freeze",
    "board_rank_1h",
    "parity_aligned",
    "parity_gaps",
}
DUP_FLAT = {
    "sl_inst_cool_enabled",
    "sl_inst_cool_sec",
    "consec_sl_enabled",
    "consec_sl_cap",
    "consec_sl_cool_h",
    "consec_sl_flat",
}
GATES_DROP = {
    "skip_btc_up",
    "require_top_n_all_abs",
    "walk_down_fill",
    "min_vol_unit",
}
STACK_DROP = {
    "daily_sl_cap",
    "flat_all_bj_open",
    "major_flip_long_min_btc",
    "daily_loss_frac",
    "sizing",
    "side",
    "allow_mid_refill",
}
LIVE_DROP = {
    "max_hold_sec",
    "daily_sl_cap",
    "flat_all_bj_open",
    "daily_loss_frac",
    "min_list_age_days",
    "side",
}

removed_log: dict = {}


def purify(path: Path) -> None:
    raw = json.loads(path.read_text(encoding="utf-8"))
    old = deepcopy(raw)
    removed: list[str] = []

    def drop(d: dict, key: str, where: str) -> None:
        if key in d:
            del d[key]
            removed.append(f"{where}.{key}")

    for k in list(TOP_DROP):
        drop(raw, k, "top")
    for k in list(DUP_FLAT):
        drop(raw, k, "top")

    g = raw.get("gates")
    if isinstance(g, dict):
        for k in list(GATES_DROP):
            drop(g, k, "gates")

    st = raw.get("stack")
    if isinstance(st, dict):
        for k in list(STACK_DROP):
            drop(st, k, "stack")

    lc = raw.get("live_cfg")
    if isinstance(lc, dict):
        for k in list(LIVE_DROP):
            drop(lc, k, "live_cfg")

    tse = raw.get("tp_sl_exit")
    if isinstance(tse, dict):
        raw["tp_sl_exit"] = {
            "limit_ord": bool(tse.get("limit_ord", True)),
            "note": "SL/trail exit only (no fixed TP)",
        }
        if "mode" in tse:
            removed.append("tp_sl_exit.mode")

    # critical vs live 18h default
    raw["max_hold_h"] = 0
    if isinstance(st, dict):
        st["max_hold_h"] = 0
    if isinstance(lc, dict):
        lc["max_hold_h"] = 0

    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    removed_log[path.name] = {
        "removed": removed,
        "parity_aligned": old.get("parity_aligned"),
        "parity_gaps": old.get("parity_gaps"),
    }
    print(path.name, "removed", len(removed))


def main() -> None:
    for name in (
        "recommend_F_A_a5g05_cs2_mfb10.json",
        "recommend_F_C_t03_a7g15.json",
    ):
        purify(ROOT / "runs" / name)

    manifest = {
        "backup_dir": str(BAK).replace("\\", "/"),
        "action": "purify_unused_off_settings",
        "engine_tp_default": "TP=0.0 (was 0.03)",
        "kept_critical": [
            "max_hold_h=0 (live default otherwise 18h)",
            "tp omitted → loader 0; trail forces 0",
            "cool/funding/deny/min_list_age/daily_loss OFF blocks removed",
        ],
        "files": removed_log,
    }
    (BAK / "PURIFY_MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (BAK / "parity_notes_from_recommend.json").write_text(
        json.dumps(
            {
                k: {
                    "parity_aligned": v.get("parity_aligned"),
                    "parity_gaps": v.get("parity_gaps"),
                }
                for k, v in removed_log.items()
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print("manifest ok →", BAK)


if __name__ == "__main__":
    main()
