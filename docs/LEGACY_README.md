# okxuai — XAU 永续官方网格（先模拟后实盘）

OKX `contract_grid` 策略跑手，标的默认 `XAU-USDT-SWAP`，中性 / 2x。

## 模式

| `OKX_MODE` | 说明 |
|------------|------|
| `demo` | OKX 模拟盘（`x-simulated-trading: 1`），需**模拟盘专用** API Key |
| `paper` | 本地纸面闭环（真实公开行情，不下交易所单）— 无 demo Key 时 `loop` 会自动回退 |
| `live` | 实盘；必须 `CONFIRM_LIVE=yes` 且你明确确认后才下单 |

## 配置

1. 复制 `.env.example` → `.env`
2. 模拟盘：填 `OKX_API_KEY/SECRET/PASSPHRASE`（在 OKX **模拟交易** 环境创建）
3. 实盘密钥可先放 `OKX_LIVE_API_*`，`CONFIRM_LIVE=no`

> 实盘 Key 不能用于模拟盘（会 401: APIKey does not match current environment）。

## 实盘自动下单（箱体密单 TP=6）

1. `.env` 中 `OKX_MODE=live` 且 **`CONFIRM_LIVE=yes`**
2. 设置 `MAX_MARGIN_USDT`（默认 300）与 `LEVER`（当前 20）
3. 启动：

```bash
python scripts/run_live_box.py          # 单实例锁 + 预检 + 每 20s
python scripts/run_live_box.py --once
python scripts/run_live_box.py --dry-run --once
```

挂单附带 **TP=6** 与 **破箱交易所 SL**；`max_lots` 与 `MAX_MARGIN_USDT×杠杆` 取更严上限。

状态：`runs/live_box_dense_latest.json`、`live_preflight_latest.json`、`live_box_dense.lock`

### Linux systemd

见 `deploy/okxuai-live.service`（改路径/用户后 `systemctl enable --now okxuai-live`）。

## 打包 exe

```bash
build_exe.bat
# 产物: dist\OKXUAI.exe
# 把 .env 放在 exe 同目录后双击即可（含「启动实盘自动下单」）
```

## 命令

```bash
pip install -r requirements.txt
python scripts/run_grid.py verify
python scripts/run_grid.py params
python scripts/run_grid.py create
python scripts/run_grid.py monitor
python scripts/run_grid.py stop
python scripts/run_grid.py loop          # 创建→监控→停止 一整轮
python scripts/run_grid.py promote-check # 实盘切换检查清单（不下单）
python scripts/run_chart.py              # 图表 UI
```

## Skills

已下载到 `skills/`：`okx-cex-bot`、`trend-grid-bot`、`btc-grid-buy-okb`。定参见 `skills/PARAM_NOTES.md`。

## 跑通记录

`runs/` 下有 `params_latest.json`、`create_latest.json`、`monitor_latest.json`、`stop_latest.json`、`loop_complete.json`。
