# Engine diff: ac24fill-era (6tmR @ 2026-09-23) → now

## Verdict

**`retest_live_6slot_anytime.py` 独立月测行为 ≈ 6tmR。**  
mar24 `4015→3264` **不是** flip-long / sidefix 接线问题（两边都是 `long=0`）。

## `retest_live_6slot_anytime.py` vs History `f1e3651/6tmR.py`

实质新增（独立 BT 默认全是 no-op）：

| 变更 | 独立月测影响 |
|------|-------------|
| `seed_day_regime_tight` / `seed_hedge_flow_side` | 未 seed → 同旧 |
| `force_entry_short` | 默认 False → 同旧 |
| `BT_ENTRY_TRACE_DAY` 诊断 | 未开 → 无 |
| flip-long **故意不写** `last_hedge_flow_side=long` | **与 6tmR 同序**（early-return + tight 挡多） |

flip-long 块：新代码只多了注释；`_run_jobs(... major_flip_long); return` 与老引擎一致。

## 真正会改数的层：`bt_intrabar.py`（Sep17 history `3Xnu` → 现）

1. 默认 `offline=False`（旧默认 `True`；stars 本来就显式 False）
2. 拉取后立刻 `_persist_key` / eviction 刷盘 → 细 K 落盘变多
3. `offline=True` 落到 `1H_fallback_*` → **raise**（Sep24 硬规定）

ac24fill 控制台大量：
`[intrabar] fail … HTTPSConnectionPool … fetch failed`  
→ 当时双触多走 **`1H_fallback_sl`**。  
之后细 K 补齐 + 现 resolver 能分清先后 → **同窗出场序/补仓波次变了**。

## 日线对照（ac24fill vs oldpath 复测）

| | ac24fill | now |
|--|----------|-----|
| eq_end | 4015.18 | 3264.48 |
| n_enter | 381 | 359 |
| n_enter_long | 0 | 0 |
| n_sl | 16 | 19 |
| n_trail | 280 | 268 |

**Day1 已分叉**：ent 27→25，trail 20→18，eq 483.4→472.2 → 复利放大到月末 −750。

## 对齐方向（若要 bit-match 4015）

优先：用 **ac24fill 当时细 K 快照** 或复现「拉失败→1H_fallback」路径做对照；  
不要再改 flip-long / tight×flip（已确认废案）。
