# 横盘箱体 + 箱内波段

## 逻辑
1. **找箱体**：近 N 根高低构成区间；宽度受限；ATR 压缩；上下沿至少各触碰 2 次  
2. **箱内开单**：价格落入下沿 `entry_zone` → 开多；落入上沿 → 开空  
3. **吃波段**：到对侧 `exit_zone` 平仓/反手  
4. **破箱**：突破缓冲带立即平仓，停止交易直到新箱体

## 命令
```bash
python scripts/run_box.py scan 1H
python scripts/run_box.py backtest 1H
python scripts/run_box.py signal 1H
```

## 1H 回测（约 14 个月，432 组参数，窗口 1/3/6/12m）
跨窗全盈利最优（偏进攻）：
- lookback **24**，max_width **3.0%**，zone **0.25**，lever **3**，atr_ratio **0.95**
- 四窗平均收益很高、回撤相对低（样本内结果，实盘会打折）

**部署建议（更稳，2x）** 见 `runs/recommend_box_swing.json`（优先选 top 中的 2x）。

## 当前信号
最近箱体已 **向上突破** → `flat`（破箱不交易）。  
等新的横盘箱体形成后再按上下沿开单。

## 文件
- `src/okxuai/box.py` — 箱体识别  
- `src/okxuai/box_swing.py` — 箱内波段  
- `runs/box_swing_1H_summary.json` — 扫参汇总  
- `runs/box_signal_latest.json` — 最新信号  
