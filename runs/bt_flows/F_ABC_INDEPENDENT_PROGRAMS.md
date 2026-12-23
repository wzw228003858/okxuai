# A / B / C — three independent live programs

updated: 2026-09-23

## Live now (A + C)

| Book | Role | Engine / star | Process | Recommend | Account |
|------|------|---------------|---------|-----------|---------|
| **A** | 主策略 | `a5g05_cs2_mfb10` | `python scripts/run_live_A.py` | `recommend_F_A_a5g05_cs2_mfb10.json` | `accounts/A.env` |
| **C** | A 补充仓 | **台账明星 `t03_a7g15`** | `python scripts/run_live_C.py` | `recommend_F_C_t03_a7g15.json` | `accounts/C.env` |
| **B** | 真反向保险 | `binv_indep`（本轮不上） | — | — | — |

C 实盘对齐 `F_C_STARS_LEDGER` 在册星 **t03_a7g15**（thr0.3% / trail 7·1.5% / tight / slday / flat_loss / mff），**不是** A 孪生，也不是 `cinv_indep`。

### 启动（一书多号）

1. A 号：`accounts/A.env`、`A2.env`、`A_xxx.env`…（不同 API）
2. C 号：`accounts/C.env`、`C2.env`…（与 A* 也不同 API）
3. `python scripts/run_live_A.py` → 一书进程加载全部 A*；`run_live_C.py` 同理
4. 状态：`runs/accounts/<stem>/`；锁：每书一把 `live_board_A.lock` / `C.lock`
5. 对齐：`python scripts/_check_live_AC_parity.py`

### Shared vs forbidden

- **可共享库**：`live_board_crush` / 成交基建（import）
- **禁止**：A、C 共用同一 API / 同一 state 目录
- 旧全局 `live_board_multi.lock` 仍给 flip05 multi；A/C 用 **per-book** 锁，可并行

### Parity（A 星栈已接 live）

已对齐：`hedge_day_open` + `majors_ref=both`、tight_block、flat_loss_bj_open、slday、cs2、mfb10、divx、hedge_flip、max_hold=0、日熔断关、复利 margin。

已知近似：30s trail vs BT 1m；divx lookback 用 live 1H tip。

## Legacy / BT notes

- `t03_a7g15`：纸面 REF（非本轮 C 实盘引擎）
- `cinv_indep`：BT 独立 C 实验线；实盘阶段 C=A 孪生优先
- B：仍 `_bt_strategy_b_loop.py` / 不上本轮

## BT scripts

- A：`scripts/_bt_stars_feb26.py` / 现网星台账
- B：`scripts/_bt_strategy_b_loop.py` + `_bt_b_insurance_autonomy.py`
- C BT 实验：`scripts/_bt_strategy_c_loop.py`（`BT_ROUND=cinv_indep`）— 与实盘孪生 C 分离
