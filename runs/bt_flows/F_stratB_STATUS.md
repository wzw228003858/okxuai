# Strategy B — 真反向保险（A+C 合亏月）

A = `a5g05_cs2_mfb10` · C = `t03_a7g15` · 各种子 500。

## 主靶（2026-09-23）

合亏 = `(A−500)+(C−500)<0`。优先四窗：

| 月 | 合亏 | HELP (B≥) | STRONG (B≥) |
|----|------|-----------|-------------|
| may24 | −642 | 821 | 1142 |
| apr25 | −488 | 744 | 988 |
| sep24 | −429 | 714 | 929 |
| feb24 | −324 | 662 | 824 |

过门：四窗均 ≥HELP；合亏月 B&lt;500 = SYNC→踢。

## 本轮

- round: `binv_indep`
- workers: **4**
- gate: `BT_GATE_MODE=ac_combo`
- windows: `may24,apr25,sep24,feb24`（`BT_WIN_ORDER=listed`）
- 启动：`python -u scripts/_bt_strategy_b_loop.py`
