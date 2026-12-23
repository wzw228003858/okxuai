# 箱体内高密度挂单（吃 6 点 / 破箱止损）

## 规则
1. 识别横盘箱体  
2. 箱内按 `step` 布密集价位：  
   - **中线以下只挂买**，TP = 入场 **+6**  
   - **中线以上只挂卖**，TP = 入场 **-6**  
   - 每个价位最多 1 笔持仓  
3. **价格突破箱体** → 全部市价平仓（止损）

## 命令
```bash
python scripts/run_box_dense.py backtest 1H
python scripts/run_box_dense.py plan 1H
```

## 回测推荐（1H，1/3/6/12 月均盈利）
见 `runs/recommend_box_dense_tp6.json`：
- take_profit **6**
- step **1.0**（最高密度）
- lookback **24**，max_width **2.5%**
- lever **20**，max_lots **10**
- atr_ratio **0.95**

样本内：四窗平均收益约 **+95%**，平均回撤约 **3.3%**（实盘会打折）。

## 当前
最近箱体已向上突破 → `flat`，先不挂单；等新箱体形成后再 `plan` 布密集单。
