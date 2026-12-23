# F Strategy D 打板台账

复利种子 500。**与 A 分书**：本表只记打板（bj01），不含 ugl_dom。
格内：**末期权益(最大回撤%)**。合计 = 各月末期相加；链式复利 = 500×Π(月末/500)。

**在册**：打板基线
**已踢**：已踢无dood过程出场, 已踢无cap过程出场, 已踢无bera过程出场, 已踢无fart过程出场, 已踢无pnut过程出场, 已踢无aave soft8出场, 已踢无wif过程出场, 已踢无act10过程出场, 已踢无2小时不回头, 已踢无4小时早段高点, 已踢无vh出场, 已踢无保险柜, 已踢无h60提前平, 已踢nocarry关跨天carry, 已踢dd6L08无sm08L, 已踢hold15多侧回撤10%, 已踢nopad关对面补位, 已踢dd6b无hold15, 已踢d20无dd6, 已踢blag403无dom2, 已踢mild_thin无blag, 已踢bare+c1h1对照, 已踢head1双跳, 已踢峰停60+禁H1div, 已踢峰停60, 已踢劣优0.3, 已踢开板对照
**栈备注**：D=打板基线独立书（与 A ugl_dom 分账）。唯一在册=打板基线 bj01_dood（0/1点 mild_thin+留carry+h1div+blag0.3%/4m+dom2+skip_dd_6h 空10%/多8%+hold15+sm08L+h60 peak≥0.2%·hold≥40+vh+park4+fade3+act10+wif+aave soft8+pnut_exit+fart_exit+bera_exit+cap_exit+dood_exit+aixbt_exit+保险柜0.6+1m；无双跳；关峰停；slots6）。2026-10-29 换锚：+dood_exit v3（空：软峰[1.8%,3)≤15m+mae≥3%+hold[10,40)+mae≥5% rc≤−3%；纸面过门；全窗Δ+328）。连续年格仍为 cap 栈未重跑。实盘：recommend_F_D_bj01_ps60_h1div.json / run_live_D.py / 图表 8767。2026-10-01 从 A 台账拆出。
**实盘**：`runs/recommend_F_D_bj01_ps60_h1div.json`

## 特殊出场

下面多单形状平仓和止损、移动止损分开，都已经在打板基线里。h60 现为 **peak≥0.2% 且 hold≥40**（`ct_shape_min_peak=0.002` / `ct_shape_min_hold_min=40`）。2026-10-22 曾试 mae5.5%+bounce5% 全窗 16484，已弃。
拦/不拦表 = 换锚前父栈 keep_trades；**不拦 = 完整基线 leave-one-out**；**拦 PnL 须带杠杆**（`pnl/px_ret×fire_rc`，禁止无杠杆 margin×rc）。设计时参考 = 当时对着哪一天哪个币抠出来的形状（不是全窗命中名单）。

### h60（已在基线·peak0.2%+hold≥40）

只看多单。持仓已满 **40** 分钟、还不到 60 分钟，下面同时成立，就在这根已收盘 1 分钟平掉。

1. 开仓以来最高浮盈曾 ≥ **0.2%**，且仍不到 1%。
2. 最近 30 根 1 分钟的收盘都在开仓价下方，这 30 根的最高价也都没有碰到开仓价。
3. 这 30 根里，收盘相对开仓价至少亏 1% 的状态一直没有断。
4. 开仓以来最大回撤至少 **3%**，当前这根收盘至少亏 3%。
5. 最近 30 根里，收盘比上一根低的步数不少于 15。整段净跌至少 1%，后一半再净跌至少 2%。

设计时参考：**CT / 2026-10-15**（实盘 1 点多；规则名 ct_shape）。参数：`ct_shape_min=30` / `min_peak=0.002` / `min_hold_min=40` / `max_hold_min=60` / `min_mae=0.03` / `net_last=0.02` / `no_touch`。月格待按本刀重跑。


拦住 **8** 笔。拦合计 **-470.8** / 不拦合计 **-765.7** / Δ **+294.8**（救到 8 / 误杀 0）。
误杀币：无。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| oct25 | H | -64.8 | -109.2 | shallow_mae | +44.4 | 救到 |
| nov25 | ASTER | -93.7 | -109.2 | shallow_mae | +15.6 | 救到 |
| feb26 | MERL | -41.0 | -63.3 | shallow_mae | +22.3 | 救到 |
| feb26 | PIPPIN | -26.3 | -48.5 | shallow_mae | +22.1 | 救到 |
| apr26 | RIVER | -55.6 | -81.3 | shallow_mae | +25.7 | 救到 |
| may26 | RECALL | -40.4 | -104.4 | sl | +64.0 | 救到 |
| jun26 | ENA | -36.3 | -88.1 | sl | +51.9 | 救到 |
| aug26 | TRUMP | -112.7 | -161.6 | shallow_mae | +48.9 | 救到 |

### vh（已在基线）

只看多单。开仓小时的下一小时，最后一根已收盘 1 分钟上，下面六条同时成立才平。

1. 开仓前 60 分钟或 90 分钟涨至少 5%。
2. 开仓价离那个窗口的高点不超过 0.5%。
3. 开仓后第 15 分钟的收盘低于开仓价。
4. 开仓后 90 分钟内的峰值不到 3%。
5. 第 15 分钟之后到第 90 分钟，最好的影线不超过 +0.5%。
6. 开仓那一小时收阴，而且下一小时的收盘仍低于该小时的收盘。

设计时参考：**VIRTUAL / 2025-01-07**（0 点多，后止损约 −131）。

拦住 **9** 笔。拦合计 **-242.1** / 不拦合计 **-482.4** / Δ **+240.4**（救到 7 / 误杀 2）。
误杀币：INJ、AVAX。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | VIRTUAL | -46.3 | -140.0 | sl | +93.7 | 救到 |
| may25 | EIGEN | -34.1 | -52.4 | shallow_mae | +18.3 | 救到 |
| jun25 | COMP | -4.7 | -6.4 | shallow_mae | +1.7 | 救到 |
| jan26 | LUNA | -16.9 | -84.2 | sl | +67.3 | 救到 |
| jan26 | DASH | -54.6 | -79.2 | shallow_mae | +24.6 | 救到 |
| feb26 | INJ | -11.3 | +16.8 | trail | -28.1 | 误杀 |
| mar26 | FIL | -17.3 | -89.1 | shallow_mae | +71.8 | 救到 |
| sep26 | AVAX | -28.0 | -16.7 | div_exit | -11.3 | 误杀 |
| sep26 | PEPE | -29.0 | -31.2 | div_exit | +2.2 | 救到 |

### 4 小时早段高点（已在基线）

只看多单。从开仓所在的那一分钟起满 4 小时，这笔还开着，下面四条同时成立，就在这根已收盘 1 分钟平掉。

1. 开仓后前 30 分钟的最高价，相对开仓价在 +1% 到 +3% 之间。
2. 满 4 小时时，这段的最高价仍是那一个，后面没有再创新高。
3. 这 4 小时 ETH 的 1 分钟收盘没有下跌（这段收盘不低于起点收盘）。
4. 最后这一小时里，1 分钟收盘往下走的步数不少于 30。

设计时参考：**CRV / 2025-01-20**（0 点多，后止损约 −200；red60=30 落在这单自己的步数上）。

拦住 **5** 笔。拦合计 **-152.7** / 不拦合计 **-582.0** / Δ **+429.4**（救到 4 / 误杀 1）。
误杀币：MU。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | CRV | -11.1 | -319.0 | sl | +307.9 | 救到 |
| mar25 | API3 | -23.6 | -48.5 | sl | +24.9 | 救到 |
| aug25 | USELESS | -6.9 | -38.6 | sl | +31.7 | 救到 |
| sep25 | H | -89.9 | -158.4 | sl | +68.5 | 救到 |
| aug26 | MU | -21.1 | -17.4 | bj_carry_1h_flat | -3.6 | 误杀 |

### 2 小时不回头（已在基线）

只看多单。开仓小时的下一小时，最后一根已收盘 1 分钟上，下面四条同时成立才平。1:00 开仓就在 2:59 这根收盘平。

1. 开仓后第 15 分钟的收盘低于开仓价。
2. 开仓到这根为止，峰值在 +1% 到 +3% 之间。
3. 第 15 分钟之后到这根，最好的影线仍低于开仓价 1%。
4. 开仓那一小时收阴，而且下一小时的收盘仍低于该小时的收盘。

设计时参考（同盘筛完只剩这三单）：**VIRTUAL / 2025-01-08**、**NOT / 2025-02-14**、**CORE / 2025-12-15**。

拦住 **3** 笔。拦合计 **-218.4** / 不拦合计 **-286.3** / Δ **+67.9**（救到 2 / 误杀 1）。
误杀币：NOT。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | VIRTUAL | -35.6 | -77.1 | sl | +41.5 | 救到 |
| feb25 | NOT | -90.4 | -90.1 | div_exit | -0.3 | 误杀 |
| dec25 | CORE | -92.4 | -119.1 | sl | +26.8 | 救到 |

### act10 过程出场（已在基线）

只看多单。事件触发，不是固定满 10 小时才判。下面同时成立才平；峰值一旦≥2% 则这条作废。

1. 开仓后前 2 小时内出现软峰，峰值在 +1% 到 +2%。
2. 峰后至少阴跌 4 小时；期间最深≤−2%，收盘≤−2% 的分钟数≥70，才认反抽窗口。
3. 反抽时最高价回到开仓附近（−1%～+1%）。
4. 之后再阴跌至少 1 小时，且红分≥52%。
5. 当前收盘不高于开仓前 60 分钟开盘×1.002，且相对开仓至少亏 2%。
6. 峰值未被收复。

设计时参考：**ACT / 2025-01-13**（0 点多，后止损）。

拦住 **7** 笔。拦合计 **-173.2** / 不拦合计 **-194.5** / Δ **+21.2**（救到 4 / 误杀 3）。
误杀币：ADA、BERA、BILL。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | ACT | -22.9 | -88.8 | sl | +65.9 | 救到 |
| jan25 | ADA | -27.6 | -13.2 | bj_carry_1h_flat | -14.4 | 误杀 |
| feb25 | BERA | -22.4 | +28.3 | trail | -50.7 | 误杀 |
| may25 | AAVE | -24.8 | -38.1 | bj_carry_1h_flat | +13.3 | 救到 |
| jun25 | TRB | -8.6 | -14.8 | div_exit | +6.2 | 救到 |
| oct25 | XPL | -22.5 | -25.7 | div_exit | +3.2 | 救到 |
| jul26 | BILL | -44.4 | -42.2 | div_exit | -2.2 | 误杀 |

### wif 过程出场（已在基线）

只看多单。事件触发。下面同时成立才平；峰值一旦≥0.5% 或曾收复则这条作废。

1. 开仓后首小时 MAE≥3%。
2. 首次触及 MAE≥3% 之后，再磨至少 600 分钟。
3. 全程峰值仍 <0.5%。
4. 当前 MAE≥6%。
5. 仍红（收盘仍低于开仓价）。
6. 从未收复开仓价。

设计时参考：**WIF / 2025-01-01**（1 点多）。

拦住 **6** 笔。拦合计 **-376.7** / 不拦合计 **-552.2** / Δ **+175.5**（救到 6 / 误杀 0）。
误杀币：无。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | WIF | -74.6 | -99.4 | shallow_mae | +24.7 | 救到 |
| jun25 | WIF | -144.3 | -187.0 | shallow_mae | +42.7 | 救到 |
| nov25 | WLFI | -25.1 | -76.9 | shallow_mae | +51.7 | 救到 |
| dec25 | ZEN | -31.8 | -52.9 | ct_shape | +21.0 | 救到 |
| apr26 | TAO | -54.0 | -66.0 | bj_carry_1h_flat | +12.1 | 救到 |
| jul26 | CAP | -46.9 | -70.1 | shallow_mae | +23.3 | 救到 |

### aave soft8 过程出场（已在基线）

只看多单。事件触发。下面同时成立才平；峰值一旦≥3% 则这条作废。

1. 开仓后前 2 小时内软峰≥1%，且**首次**摸到 1% 的持仓分钟数≥8（软峰计时从路径 0 走，不用 trail 已抬峰）。
2. 持仓已满 4 小时。
3. 全程路径峰值仍 <3%。
4. 当前收盘相对开仓 ≤−5%，且仍红。
5. 首次收盘≤−1% 之后，从未收复开仓价。

设计时参考：**AAVE / 2025-01-20**（1 点多，后止损）。

拦住 **11** 笔。拦合计 **-669.4** / 不拦合计 **-977.7** / Δ **+308.3**（救到 9 / 误杀 2）。
误杀币：DOGE、RE。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | LINK | -35.6 | -69.3 | sl | +33.6 | 救到 |
| jan25 | AAVE | -35.4 | -69.3 | sl | +33.9 | 救到 |
| jan25 | DOGE | -66.2 | -55.4 | div_exit | -10.8 | 误杀 |
| jan25 | ONDO | -51.5 | -99.6 | sl | +48.2 | 救到 |
| may25 | NEIRO | -126.4 | -158.0 | sl | +31.6 | 救到 |
| jun25 | XRP | -55.2 | -66.7 | bj_carry_1h_flat | +11.4 | 救到 |
| nov25 | UNI | -89.4 | -176.1 | sl | +86.7 | 救到 |
| may26 | LAB | -50.6 | -94.7 | sl | +44.0 | 救到 |
| jul26 | ZEC | -14.2 | -19.6 | div_exit | +5.3 | 救到 |
| jul26 | RE | -98.6 | -78.7 | act10_exit | -19.9 | 误杀 |
| sep26 | FIL | -46.2 | -90.3 | sl | +44.2 | 救到 |

### pnut 过程出场（已在基线）

只看多单。事件触发。下面同时成立才平；峰值一旦≥3% 或首触1%过晚则作废。

1. 开仓后前 2 小时内软峰≥1%，且**首次**摸到 1% 的持仓分钟数≤15。
2. 全程路径峰值仍 <3%。
3. 先摸 MAE≥3% 之后，收盘曾 >−2%（ease）。
4. **首次**摸 MAE≥5% 时持仓已 ≥600 分钟，且当根仍红 → 市价平。
5. 不因回到开仓价作废（有别于 aave）。

设计时参考：**PNUT / 2025-01-13**（0 点多，后止损）。参数：`pnut_exit=true`。纸面筛须带杠杆；全窗 jan25–sep26 合计 17543.6（vs 无 pnut 17350.4）。

拦住 **10** 笔。拦合计 **-554.2** / 不拦合计 **-764.1** / Δ **+209.9**（救到 9 / 误杀 1）。
误杀币：WLD。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| jan25 | PNUT | -40.3 | -86.4 | sl | +46.1 | 救到 |
| jan25 | DOGE | -62.4 | -66.2 | aave_exit | +3.7 | 救到 |
| apr25 | AVAX | -24.9 | -25.3 | bj_carry_1h_flat | +0.4 | 救到 |
| jun25 | KAITO | -43.4 | -49.5 | div_exit | +6.0 | 救到 |
| jul25 | OP | -115.4 | -232.3 | sl | +116.9 | 救到 |
| aug25 | BABY | -39.5 | -66.5 | bj_carry_1h_flat | +27.0 | 救到 |
| nov25 | UNI | -86.5 | -89.4 | aave_exit | +2.9 | 救到 |
| dec25 | XPL | -45.1 | -92.6 | sl | +47.5 | 救到 |
| jul26 | ALLO | -54.6 | -81.4 | bj_carry_1h_flat | +26.8 | 救到 |
| sep26 | WLD | -42.2 | +25.4 | trail | -67.5 | 误杀 |

### fart 过程出场（已在基线）

只看多单。事件触发。下面同时成立才平；峰值一旦≥1% 或 mae3 后再缓则作废。

1. 开仓以来最高浮盈曾 ≥ **0.5%**，且始终 <1%。
2. 首 60 分钟内 MAE 曾 ≥2%。
3. 摸 MAE≥2% 之后，收盘曾 >−1%（缓）。
4. 摸 MAE≥3% 之后至开火，收盘从未 >−1.5%（禁再缓）。
5. 持仓 ≥60 分钟，MAE≥5% 且收盘 rc≤−5% 仍红 → 市价平。

设计时参考：**FARTCOIN / 2025-02-23**（0 点多，后止损）。参数：`fart_exit=true`。纸面筛（不拦=pnut keep_trades，拦带杠杆）n=5 误杀20% 过门；全窗 jan25–sep26 合计 **17682.7**（vs 无 fart 17543.6，Δ+139.1）。

拦住 **5** 笔。拦合计 **-245.2** / 不拦合计 **-360.9** / Δ **+115.8**（救到 4 / 误杀 1）。
误杀币：XPL。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| feb25 | FARTCOIN | -71.9 | -134.2 | sl | +62.3 | 救到 |
| may25 | VIRTUAL | -32.8 | -51.5 | shallow_mae | +18.7 | 救到 |
| may25 | ETHFI | -31.5 | -48.8 | shallow_mae | +17.2 | 救到 |
| oct25 | MOODENG | -67.5 | -85.1 | shallow_mae | +17.5 | 救到 |
| jan26 | XPL | -41.4 | -41.3 | div_exit | -0.1 | 误杀 |

### bera 过程出场（已在基线）

只看空单。事件触发。下面同时成立才平；峰≥0.4%、soft后mae≥4.5%、deep分钟>25 则作废。

1. 首 60 分钟 MAE ≥3%。
2. 全程峰值仍 <0.4%。
3. 摸 MAE≥3% 后持仓≥30，收盘 rc>−2% 记 soft；soft 还必须落在持仓 90–120 分钟。
4. soft 之后 mae 一旦≥4.5% 作废；rc≤−3% 的分钟累计 ≤25。
5. 持仓≥120 且 soft 后≥30 分钟，mae∈[3%,4.5) 且 rc≤−2% → 市价平。

设计时参考：**BERA / 2025-02-09**（1 点空，后止损）。参数：`bera_exit=true`。纸面筛 n=3 误杀0%（**未过门 n&lt;5**）；用户 2026-10-26 定点上线。全窗月格见 cool `bj01_bera`。

拦住 **3** 笔。拦合计 **-80.6** / 不拦合计 **-311.4** / Δ **+230.8**（救到 3 / 误杀 0）。
误杀币：无。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| dec25 | H | -33.6 | -128.6 | sl | +95.0 | 救到 |
| feb25 | BERA | -26.7 | -119.0 | sl | +92.3 | 救到 |
| may25 | ETHFI | -20.3 | -63.8 | sl | +43.5 | 救到 |

### cap 过程出场（已在基线）

只看多单。事件触发。下面同时成立才平；峰值一旦≥3% 则作废。

1. 开仓以来影线峰 ∈ **[2%, 3%)**。
2. 峰出现之后，1m 收盘曾回到 **≥ +1%**。
3. 持仓分钟 ∈ **[35, 65)**。
4. MAE≥5% 且收盘 rc≤−5% 仍红 → 市价平。

设计时参考：**CAP / 2026-10-26**（0 点多，后止损）。参数：`cap_exit=true`。纸面筛（不拦=fart keep_trades，拦带杠杆）n=6 误杀16.7% 过门；全窗月格见 cool `bj01_cap`。

拦住 **6** 笔。拦合计 **-511.4** / 不拦合计 **-644.1** / Δ **+132.7**（救到 5 / 误杀 1）。
误杀币：ACH。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| apr26 | LAB | -107.9 | -151.7 | sl | +43.9 | 救到 |
| aug25 | BIO | -158.8 | -237.0 | sl | +78.2 | 救到 |
| jan25 | ACH | -61.5 | +11.0 | trail | -72.5 | 误杀 |
| jun26 | WLD | -51.2 | -99.1 | sl | +47.9 | 救到 |
| mar26 | RESOLV | -73.9 | -84.2 | div_exit | +10.2 | 救到 |
| may26 | BSB | -58.1 | -83.2 | sl | +25.0 | 救到 |

### dood 过程出场（已在基线）

只看空单。事件触发。下面同时成立才平；峰值一旦≥3% 则作废。

1. 开仓以来影线峰 ∈ **[1.8%, 3%)**，且峰出现时刻 ≤ **15** 分钟。
2. 峰出现之后，MAE 曾 ≥ **3%**。
3. 持仓分钟 ∈ **[10, 40)**。
4. MAE≥5% 且收盘 rc≤−3% 仍红 → 市价平。

设计时参考：**DOOD / 2026-10-27**（0 点空，后止损）。参数：`dood_exit=true`。纸面筛（不拦=cap keep_trades，拦带杠杆）n=5 误杀20% 过门；全窗 jan25–sep26 合计 **18506.1**（vs 无 dood 18178.1，Δ+328；最差月 aug25 −32.9）。全窗月格见 cool `bj01_dood`。

拦住 **5** 笔。拦合计 **-220.6** / 不拦合计 **-346.7** / Δ **+126.1**（救到 4 / 误杀 1）。
误杀币：WLFI。

拦与不拦对照（不拦 = 触发后只走 SL10% + trail arm3%/gap0.5%，最长 72h；误杀 = 拦不如不拦，须拦≥不拦才合格）：

| 月 | 币 | 拦 | 不拦 | 出路 | Δ | 标签 |
|----|----|---:|-----:|------|---:|------|
| aug25 | WLFI | -31.8 | +11.9 | trail | -43.7 | 误杀 |
| dec25 | BEAT | -70.3 | -125.0 | sl | +54.6 | 救到 |
| may25 | MOODENG | -34.4 | -60.2 | sl | +25.8 | 救到 |
| nov25 | H | -57.2 | -102.0 | sl | +44.8 | 救到 |
| sep26 | USELESS | -26.9 | -71.3 | sl | +44.5 | 救到 |


## 摘要（合计 / 链式复利）

| 变体 | 合计 | 链式复利 |
|------|------:|------:|
| 打板基线 | 18506.1 | 6673664.3 |

## 连续年（不进上面的合计/链式）

| 变体 | 年末总权益 | 交易本金 | 保险柜 | 自年初最大回撤% |
|------|----------:|--------:|------:|----------------:|
| 打板基线连续年 | 39139.3 | 23683.6 | 15455.7 | 50.8 |

## 月表 25年1月–25年6月

| 变体 | 25年1月 | 25年2月 | 25年3月 | 25年4月 | 25年5月 | 25年6月 |
|------|------:|------:|------:|------:|------:|------:|
| 打板基线 | 1044.0(29.6) | 976.6(27.7) | 303.5(69.4) | 761.7(52.3) | 705.1(52.6) | 683.0(35.0) |

## 月表 25年7月–25年12月

| 变体 | 25年7月 | 25年8月 | 25年9月 | 25年10月 | 25年11月 | 25年12月 |
|------|------:|------:|------:|------:|------:|------:|
| 打板基线 | 1737.6(27.2) | 414.3(60.3) | 465.9(46.7) | 947.7(45.1) | 514.4(52.8) | 828.5(34.6) |

## 月表 26年1月–26年6月

| 变体 | 26年1月 | 26年2月 | 26年3月 | 26年4月 | 26年5月 | 26年6月 |
|------|------:|------:|------:|------:|------:|------:|
| 打板基线 | 1508.4(56.1) | 465.8(48.6) | 584.7(40.8) | 1307.5(44.0) | 1486.2(36.5) | 1634.8(23.2) |

## 月表 26年7月–26年9月

| 变体 | 26年7月 | 26年8月 | 26年9月 |
|------|------:|------:|------:|
| 打板基线 | 865.7(44.1) | 442.2(49.2) | 828.5(29.0) |

## 打板基线连续年月末路径

同一打板栈（cap + bera + fart + pnut + aave + h60 peak≥0.2%·hold≥40 + aixbt）+ 保险柜 f=0.6，种子 500 从 2025-10-01 连续放到 2026-10-01，月与月之间不重开。格内是月末**总权益**。括号回撤从这一年起点累计，不能和上面按月重开的回撤比。

年末总权益 **39139.3** = 交易本金 23683.6 + 保险柜 15455.7，自年初累计最大回撤 50.8%。

### 连续年末总权益 25年7月–25年12月

| 变体 | 25年7月 | 25年8月 | 25年9月 | 25年10月 | 25年11月 | 25年12月 |
|------|------:|------:|------:|------:|------:|------:|
| 打板基线连续年 | — | — | — | 947.7(45.1) | 915.4(50.8) | 1336.7(50.8) |

### 连续年末总权益 26年1月–26年6月

| 变体 | 26年1月 | 26年2月 | 26年3月 | 26年4月 | 26年5月 | 26年6月 |
|------|------:|------:|------:|------:|------:|------:|
| 打板基线连续年 | 3438.7(50.8) | 3462.5(50.8) | 4263.9(50.8) | 8829.5(50.8) | 12806.0(50.8) | 26702.9(50.8) |

### 连续年末总权益 26年7月–26年9月

| 变体 | 26年7月 | 26年8月 | 26年9月 |
|------|------:|------:|------:|
| 打板基线连续年 | 41912.8(50.8) | 35906.4(50.8) | 39139.3(50.8) |

## 已踢（附录）

| 变体 | 25年1月 | 25年2月 | 25年3月 | 25年4月 | 25年5月 | 25年6月 | 25年7月 | 25年8月 | 25年9月 | 25年10月 | 25年11月 | 25年12月 | 26年1月 | 26年2月 | 26年3月 | 26年4月 | 26年5月 | 26年6月 | 26年7月 | 26年8月 | 26年9月 |
|------|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|------:|
| 已踢无dood过程出场 | 1044.0(29.6) | 976.6(27.7) | 303.5(69.4) | 761.7(52.3) | 644.7(57.1) | 683.0(35.0) | 1737.6(27.2) | 447.2(60.3) | 465.9(46.7) | 947.7(45.1) | 468.2(57.2) | 781.2(38.3) | 1508.4(56.1) | 465.8(48.6) | 584.7(40.8) | 1307.5(44.0) | 1486.2(36.5) | 1634.8(23.2) | 865.7(44.1) | 442.2(49.2) | 621.5(40.6) |
| 已踢无cap过程出场 | 1122.8(29.6) | 976.6(27.7) | 303.5(69.4) | 761.7(52.3) | 644.7(57.1) | 683.0(35.0) | 1737.6(27.2) | 357.0(68.5) | 465.9(46.7) | 947.7(45.1) | 468.2(57.2) | 781.2(38.3) | 1508.4(56.1) | 465.8(48.6) | 582.2(40.8) | 1240.1(44.0) | 1436.4(36.5) | 1520.4(30.4) | 865.7(44.1) | 442.2(49.2) | 621.5(40.6) |
| 已踢无bera过程出场 | 1122.8(29.6) | 868.5(31.9) | 303.5(69.4) | 761.7(52.3) | 577.9(61.7) | 683.0(35.0) | 1737.6(27.2) | 357.0(68.5) | 465.9(46.7) | 947.7(45.1) | 468.2(57.2) | 706.2(39.0) | 1508.4(56.1) | 465.8(48.6) | 582.2(40.8) | 1240.1(44.0) | 1436.4(36.5) | 1520.4(30.4) | 865.7(44.1) | 442.2(49.2) | 621.5(40.6) |
| 已踢无fart过程出场 | 1122.8(29.6) | 810.9(33.2) | 303.5(69.4) | 761.7(52.3) | 519.3(64.0) | 683.0(35.0) | 1737.6(27.2) | 357.0(68.5) | 465.9(46.7) | 921.2(45.4) | 468.2(57.2) | 706.2(39.0) | 1512.0(56.0) | 465.8(48.6) | 582.2(40.8) | 1240.1(44.0) | 1436.4(36.5) | 1520.4(30.4) | 865.7(44.1) | 442.2(49.2) | 621.5(40.6) |
| 已踢无pnut过程出场 | 1054.6(29.6) | 810.9(33.2) | 303.5(69.4) | 875.2(45.9) | 519.3(64.0) | 677.2(35.1) | 1592.8(27.2) | 280.2(69.5) | 465.9(46.7) | 921.2(45.4) | 467.9(57.3) | 661.0(39.6) | 1512.0(56.0) | 465.8(48.6) | 582.2(40.8) | 1240.1(44.0) | 1436.4(36.5) | 1520.4(30.4) | 812.1(48.1) | 442.2(49.2) | 709.5(40.6) |
| 已踢无aave soft8出场 | 659.8(29.6) | 618.3(49.4) | 339.9(65.6) | 847.1(45.9) | 444.2(69.2) | 787.8(33.8) | 1592.8(27.2) | 280.2(69.5) | 420.8(51.9) | 979.2(45.4) | 460.1(58.0) | 551.8(49.5) | 1512.0(56.0) | 465.8(48.6) | 593.0(40.5) | 1240.1(44.0) | 1345.4(36.5) | 1520.4(30.4) | 819.8(50.0) | 442.2(49.2) | 593.4(40.6) |
| 已踢无wif过程出场 | 616.5(34.2) | 618.3(49.4) | 339.9(65.6) | 847.1(45.9) | 444.2(69.2) | 722.9(34.5) | 1592.8(27.2) | 280.2(69.5) | 420.8(51.9) | 979.2(45.4) | 418.2(59.2) | 551.8(49.5) | 1512.0(56.0) | 465.8(48.6) | 593.0(40.5) | 1145.1(44.0) | 1345.4(36.5) | 1520.4(30.4) | 789.9(50.0) | 442.2(49.2) | 593.4(40.6) |
| 已踢无act10过程出场 | 524.7(34.2) | 658.1(48.9) | 339.9(65.6) | 847.1(45.9) | 504.8(69.2) | 677.5(35.1) | 1592.8(27.2) | 280.2(69.5) | 420.8(51.9) | 970.9(45.5) | 418.2(59.2) | 551.8(49.5) | 1512.0(56.0) | 465.8(48.6) | 593.0(40.5) | 1145.1(44.0) | 1345.4(36.5) | 1520.4(30.4) | 659.5(58.8) | 442.2(49.2) | 593.4(40.6) |
| 已踢无2小时不回头 | 468.8(34.5) | 658.4(48.8) | 339.9(65.6) | 847.1(45.9) | 504.8(69.2) | 677.5(35.1) | 1592.8(27.2) | 280.2(69.5) | 420.8(51.9) | 970.9(45.5) | 418.2(59.2) | 530.1(49.9) | 1512.0(56.0) | 465.8(48.6) | 593.0(40.5) | 1145.1(44.0) | 1345.4(36.5) | 1520.4(30.4) | 659.5(58.8) | 442.2(49.2) | 593.4(40.6) |
| 已踢无4小时早段高点 | 318.8(54.5) | 658.4(48.8) | 298.4(66.1) | 847.1(45.9) | 504.8(69.2) | 677.5(35.1) | 1592.8(27.2) | 263.6(71.3) | 352.9(51.9) | 970.9(45.5) | 418.2(59.2) | 530.1(49.9) | 1512.0(56.0) | 465.8(48.6) | 593.0(40.5) | 1145.1(44.0) | 1345.4(36.5) | 1520.4(30.4) | 659.5(58.8) | 564.4(46.7) | 593.4(40.6) |
| 已踢无vh出场 | 228.0(59.0) | 658.4(48.8) | 298.4(66.1) | 847.1(45.9) | 480.0(70.8) | 674.8(35.1) | 1592.8(27.2) | 263.6(71.3) | 352.9(51.9) | 970.9(45.5) | 418.2(59.2) | 530.1(49.9) | 1265.4(57.5) | 495.6(48.6) | 504.9(49.4) | 1145.1(44.0) | 1345.4(36.5) | 1520.4(30.4) | 659.5(58.8) | 564.4(46.7) | 603.3(40.6) |
| 已踢无保险柜 | — | — | — | — | — | — | — | — | — | 931.5(53.4) | 373.2(64.6) | 471.0(58.0) | 1303.7(62.1) | 492.1(48.6) | 464.0(52.5) | 1261.7(44.4) | 1464.1(39.9) | 1708.3(33.6) | 612.6(65.1) | 526.4(54.2) | 574.4(41.2) |
| 已踢无h60提前平 | — | — | — | — | — | — | — | — | — | 784.8(57.9) | 360.3(64.6) | 636.4(45.2) | 1303.7(62.1) | 343.5(61.9) | 457.1(52.5) | 1213.6(44.4) | 1263.1(39.9) | 1502.8(40.1) | 612.6(65.1) | 476.9(58.5) | 574.4(41.2) |
| 已踢nocarry关跨天carry | — | — | — | — | — | — | 1068.3(38.8) | 297.5(78.1) | 431.7(42.0) | 2831.9(59.0) | 441.8(58.6) | 741.2(45.1) | 1344.5(63.3) | 681.3(42.4) | 463.4(53.8) | 3801.7(35.5) | 1320.7(41.1) | 2765.8(39.4) | 526.9(57.0) | 817.3(54.2) | 468.1(49.2) |
| 已踢dd6L08无sm08L | — | — | — | — | — | — | — | — | — | 2874.8(52.1) | 250.1(66.5) | 681.5(48.1) | 1209.8(64.1) | 555.2(44.4) | 343.2(57.1) | 2365.4(43.5) | 1127.1(52.7) | 2208.4(39.4) | 852.7(60.5) | 1074.9(42.4) | 811.8(32.0) |
| 已踢hold15多侧回撤10% | — | — | — | — | — | — | — | — | — | 2270.1(52.1) | 250.0(66.5) | 777.3(48.2) | 1101.3(64.1) | 480.1(43.6) | 314.6(63.0) | 2941.6(43.5) | 1395.7(52.7) | 2128.8(39.4) | 852.7(60.5) | 1074.9(42.4) | 816.9(32.0) |
| 已踢nopad关对面补位 | — | — | — | — | — | — | — | — | — | — | — | — | 1247.1(64.1) | 527.0(43.0) | 256.3(68.4) | 3029.0(44.2) | 1128.2(50.6) | 2205.0(39.4) | 765.2(65.1) | 1618.0(42.4) | 603.7(37.2) |
| 已踢dd6b无hold15 | — | — | — | — | — | — | — | — | — | — | — | — | 1138.1(64.1) | 497.5(41.5) | 313.3(64.2) | 5892.1(33.5) | 1334.4(52.7) | 1719.5(39.4) | 950.6(60.8) | 560.5(50.9) | 1522.5(33.6) |
| 已踢d20无dd6 | — | — | — | — | — | — | — | — | — | — | — | — | 1163.8(64.1) | 179.7(71.7) | 337.7(61.4) | 5166.0(33.5) | 2122.5(46.7) | 1658.7(39.4) | 967.5(60.8) | 492.4(50.9) | 1290.9(33.6) |
| 已踢blag403无dom2 | — | — | — | — | — | — | — | — | — | — | — | — | 259.4(64.6) | 94.8(81.9) | 508.2(54.9) | 5534.0(33.5) | 2067.8(37.8) | 1262.0(44.0) | 730.6(55.7) | 336.3(65.3) | 882.5(33.6) |
| 已踢mild_thin无blag | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | 592.2(46.1) |
| 已踢bare+c1h1对照 | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | — | 332.7(61.2) |
| 已踢head1双跳 | — | — | — | — | — | — | — | — | — | — | — | — | 89.5(87.0) | 1265.4(54.1) | 867.2(62.0) | 1037.2(67.8) | 246.1(71.3) | 579.6(56.8) | 837.5(39.7) | 849.9(37.4) | 245.8(76.1) |
| 已踢峰停60+禁H1div | — | — | — | — | — | — | — | — | — | — | — | — | 162.8(80.8) | 1342.5(39.5) | 731.5(47.5) | 981.6(46.5) | 256.9(63.3) | 592.4(36.9) | 488.9(44.7) | 776.8(31.0) | 149.5(82.0) |
| 已踢峰停60 | — | — | — | — | — | — | — | — | — | — | — | — | 177.2(81.7) | 4073.5(39.3) | 1596.0(45.3) | 3036.6(39.9) | 500.8(63.2) | 2231.0(32.8) | 717.5(53.1) | 1730.1(29.2) | — |
| 已踢劣优0.3 | — | — | — | — | — | — | — | — | — | — | — | — | 178.6(78.7) | 2755.8(38.7) | 1948.2(45.2) | 2495.7(41.2) | 361.8(63.5) | 891.9(42.2) | 612.3(54.0) | 1482.3(39.4) | — |
| 已踢开板对照 | — | — | — | — | — | — | — | — | — | — | — | — | 81.9(88.4) | 1315.3(54.1) | 648.8(71.2) | 1037.2(67.8) | 246.6(71.3) | 552.6(57.7) | 837.5(39.7) | 892.7(37.4) | — |

## 证据索引（有数格）

| 变体 | 月 | 权益 | 来源 |
|------|----|---:|------|
| 打板基线 | 25年1月 | 1044.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_jan25_daily.csv` |
| 打板基线 | 25年2月 | 976.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_feb25_daily.csv` |
| 打板基线 | 25年3月 | 303.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_mar25_daily.csv` |
| 打板基线 | 25年4月 | 761.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_apr25_daily.csv` |
| 打板基线 | 25年5月 | 705.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_may25_daily.csv` |
| 打板基线 | 25年6月 | 683.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_jun25_daily.csv` |
| 打板基线 | 25年7月 | 1737.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_jul25_daily.csv` |
| 打板基线 | 25年8月 | 414.3 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_aug25_daily.csv` |
| 打板基线 | 25年9月 | 465.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_sep25_daily.csv` |
| 打板基线 | 25年10月 | 947.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_oct25_daily.csv` |
| 打板基线 | 25年11月 | 514.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_nov25_daily.csv` |
| 打板基线 | 25年12月 | 828.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_dec25_daily.csv` |
| 打板基线 | 26年1月 | 1508.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_jan26_daily.csv` |
| 打板基线 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_feb26_daily.csv` |
| 打板基线 | 26年3月 | 584.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_mar26_daily.csv` |
| 打板基线 | 26年4月 | 1307.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_apr26_daily.csv` |
| 打板基线 | 26年5月 | 1486.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_may26_daily.csv` |
| 打板基线 | 26年6月 | 1634.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_jun26_daily.csv` |
| 打板基线 | 26年7月 | 865.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_jul26_daily.csv` |
| 打板基线 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_aug26_daily.csv` |
| 打板基线 | 26年9月 | 828.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dood_sep26_daily.csv` |
| 已踢无dood过程出场 | 25年1月 | 1044.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_jan25_daily.csv` |
| 已踢无dood过程出场 | 25年2月 | 976.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_feb25_daily.csv` |
| 已踢无dood过程出场 | 25年3月 | 303.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_mar25_daily.csv` |
| 已踢无dood过程出场 | 25年4月 | 761.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_apr25_daily.csv` |
| 已踢无dood过程出场 | 25年5月 | 644.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_may25_daily.csv` |
| 已踢无dood过程出场 | 25年6月 | 683.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_jun25_daily.csv` |
| 已踢无dood过程出场 | 25年7月 | 1737.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_jul25_daily.csv` |
| 已踢无dood过程出场 | 25年8月 | 447.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_aug25_daily.csv` |
| 已踢无dood过程出场 | 25年9月 | 465.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_sep25_daily.csv` |
| 已踢无dood过程出场 | 25年10月 | 947.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_oct25_daily.csv` |
| 已踢无dood过程出场 | 25年11月 | 468.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_nov25_daily.csv` |
| 已踢无dood过程出场 | 25年12月 | 781.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_dec25_daily.csv` |
| 已踢无dood过程出场 | 26年1月 | 1508.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_jan26_daily.csv` |
| 已踢无dood过程出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_feb26_daily.csv` |
| 已踢无dood过程出场 | 26年3月 | 584.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_mar26_daily.csv` |
| 已踢无dood过程出场 | 26年4月 | 1307.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_apr26_daily.csv` |
| 已踢无dood过程出场 | 26年5月 | 1486.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_may26_daily.csv` |
| 已踢无dood过程出场 | 26年6月 | 1634.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_jun26_daily.csv` |
| 已踢无dood过程出场 | 26年7月 | 865.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_jul26_daily.csv` |
| 已踢无dood过程出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_aug26_daily.csv` |
| 已踢无dood过程出场 | 26年9月 | 621.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_cap_sep26_daily.csv` |
| 已踢无cap过程出场 | 25年1月 | 1122.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_jan25_daily.csv` |
| 已踢无cap过程出场 | 25年2月 | 976.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_feb25_daily.csv` |
| 已踢无cap过程出场 | 25年3月 | 303.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_mar25_daily.csv` |
| 已踢无cap过程出场 | 25年4月 | 761.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_apr25_daily.csv` |
| 已踢无cap过程出场 | 25年5月 | 644.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_may25_daily.csv` |
| 已踢无cap过程出场 | 25年6月 | 683.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_jun25_daily.csv` |
| 已踢无cap过程出场 | 25年7月 | 1737.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_jul25_daily.csv` |
| 已踢无cap过程出场 | 25年8月 | 357.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_aug25_daily.csv` |
| 已踢无cap过程出场 | 25年9月 | 465.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_sep25_daily.csv` |
| 已踢无cap过程出场 | 25年10月 | 947.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_oct25_daily.csv` |
| 已踢无cap过程出场 | 25年11月 | 468.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_nov25_daily.csv` |
| 已踢无cap过程出场 | 25年12月 | 781.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_dec25_daily.csv` |
| 已踢无cap过程出场 | 26年1月 | 1508.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_jan26_daily.csv` |
| 已踢无cap过程出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_feb26_daily.csv` |
| 已踢无cap过程出场 | 26年3月 | 582.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_mar26_daily.csv` |
| 已踢无cap过程出场 | 26年4月 | 1240.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_apr26_daily.csv` |
| 已踢无cap过程出场 | 26年5月 | 1436.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_may26_daily.csv` |
| 已踢无cap过程出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_jun26_daily.csv` |
| 已踢无cap过程出场 | 26年7月 | 865.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_jul26_daily.csv` |
| 已踢无cap过程出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_aug26_daily.csv` |
| 已踢无cap过程出场 | 26年9月 | 621.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_bera_sep26_daily.csv` |
| 已踢无bera过程出场 | 25年1月 | 1122.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_jan25_daily.csv` |
| 已踢无bera过程出场 | 25年2月 | 868.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_feb25_daily.csv` |
| 已踢无bera过程出场 | 25年3月 | 303.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_mar25_daily.csv` |
| 已踢无bera过程出场 | 25年4月 | 761.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_apr25_daily.csv` |
| 已踢无bera过程出场 | 25年5月 | 577.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_may25_daily.csv` |
| 已踢无bera过程出场 | 25年6月 | 683.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_jun25_daily.csv` |
| 已踢无bera过程出场 | 25年7月 | 1737.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_jul25_daily.csv` |
| 已踢无bera过程出场 | 25年8月 | 357.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_aug25_daily.csv` |
| 已踢无bera过程出场 | 25年9月 | 465.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_sep25_daily.csv` |
| 已踢无bera过程出场 | 25年10月 | 947.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_oct25_daily.csv` |
| 已踢无bera过程出场 | 25年11月 | 468.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_nov25_daily.csv` |
| 已踢无bera过程出场 | 25年12月 | 706.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_dec25_daily.csv` |
| 已踢无bera过程出场 | 26年1月 | 1508.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_jan26_daily.csv` |
| 已踢无bera过程出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_feb26_daily.csv` |
| 已踢无bera过程出场 | 26年3月 | 582.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_mar26_daily.csv` |
| 已踢无bera过程出场 | 26年4月 | 1240.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_apr26_daily.csv` |
| 已踢无bera过程出场 | 26年5月 | 1436.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_may26_daily.csv` |
| 已踢无bera过程出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_jun26_daily.csv` |
| 已踢无bera过程出场 | 26年7月 | 865.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_jul26_daily.csv` |
| 已踢无bera过程出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_aug26_daily.csv` |
| 已踢无bera过程出场 | 26年9月 | 621.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fart_sep26_daily.csv` |
| 已踢无fart过程出场 | 25年1月 | 1122.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_jan25_daily.csv` |
| 已踢无fart过程出场 | 25年2月 | 810.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_feb25_daily.csv` |
| 已踢无fart过程出场 | 25年3月 | 303.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_mar25_daily.csv` |
| 已踢无fart过程出场 | 25年4月 | 761.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_apr25_daily.csv` |
| 已踢无fart过程出场 | 25年5月 | 519.3 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_may25_daily.csv` |
| 已踢无fart过程出场 | 25年6月 | 683.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_jun25_daily.csv` |
| 已踢无fart过程出场 | 25年7月 | 1737.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_jul25_daily.csv` |
| 已踢无fart过程出场 | 25年8月 | 357.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_aug25_daily.csv` |
| 已踢无fart过程出场 | 25年9月 | 465.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_sep25_daily.csv` |
| 已踢无fart过程出场 | 25年10月 | 921.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_oct25_daily.csv` |
| 已踢无fart过程出场 | 25年11月 | 468.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_nov25_daily.csv` |
| 已踢无fart过程出场 | 25年12月 | 706.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_dec25_daily.csv` |
| 已踢无fart过程出场 | 26年1月 | 1512.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_jan26_daily.csv` |
| 已踢无fart过程出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_feb26_daily.csv` |
| 已踢无fart过程出场 | 26年3月 | 582.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_mar26_daily.csv` |
| 已踢无fart过程出场 | 26年4月 | 1240.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_apr26_daily.csv` |
| 已踢无fart过程出场 | 26年5月 | 1436.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_may26_daily.csv` |
| 已踢无fart过程出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_jun26_daily.csv` |
| 已踢无fart过程出场 | 26年7月 | 865.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_jul26_daily.csv` |
| 已踢无fart过程出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_aug26_daily.csv` |
| 已踢无fart过程出场 | 26年9月 | 621.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_pnut_sep26_daily.csv` |
| 已踢无pnut过程出场 | 25年1月 | 1054.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_jan25_daily.csv` |
| 已踢无pnut过程出场 | 25年2月 | 810.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_feb25_daily.csv` |
| 已踢无pnut过程出场 | 25年3月 | 303.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_mar25_daily.csv` |
| 已踢无pnut过程出场 | 25年4月 | 875.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_apr25_daily.csv` |
| 已踢无pnut过程出场 | 25年5月 | 519.3 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_may25_daily.csv` |
| 已踢无pnut过程出场 | 25年6月 | 677.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_jun25_daily.csv` |
| 已踢无pnut过程出场 | 25年7月 | 1592.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_jul25_daily.csv` |
| 已踢无pnut过程出场 | 25年8月 | 280.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_aug25_daily.csv` |
| 已踢无pnut过程出场 | 25年9月 | 465.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_sep25_daily.csv` |
| 已踢无pnut过程出场 | 25年10月 | 921.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_oct25_daily.csv` |
| 已踢无pnut过程出场 | 25年11月 | 467.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_nov25_daily.csv` |
| 已踢无pnut过程出场 | 25年12月 | 661.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_dec25_daily.csv` |
| 已踢无pnut过程出场 | 26年1月 | 1512.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_jan26_daily.csv` |
| 已踢无pnut过程出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_feb26_daily.csv` |
| 已踢无pnut过程出场 | 26年3月 | 582.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_mar26_daily.csv` |
| 已踢无pnut过程出场 | 26年4月 | 1240.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_apr26_daily.csv` |
| 已踢无pnut过程出场 | 26年5月 | 1436.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_may26_daily.csv` |
| 已踢无pnut过程出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_jun26_daily.csv` |
| 已踢无pnut过程出场 | 26年7月 | 812.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_jul26_daily.csv` |
| 已踢无pnut过程出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_aug26_daily.csv` |
| 已踢无pnut过程出场 | 26年9月 | 709.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aave_sep26_daily.csv` |
| 已踢无aave soft8出场 | 25年1月 | 659.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_jan25_daily.csv` |
| 已踢无aave soft8出场 | 25年2月 | 618.3 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_feb25_daily.csv` |
| 已踢无aave soft8出场 | 25年3月 | 339.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_mar25_daily.csv` |
| 已踢无aave soft8出场 | 25年4月 | 847.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_apr25_daily.csv` |
| 已踢无aave soft8出场 | 25年5月 | 444.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_may25_daily.csv` |
| 已踢无aave soft8出场 | 25年6月 | 787.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_jun25_daily.csv` |
| 已踢无aave soft8出场 | 25年7月 | 1592.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_jul25_daily.csv` |
| 已踢无aave soft8出场 | 25年8月 | 280.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_aug25_daily.csv` |
| 已踢无aave soft8出场 | 25年9月 | 420.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_sep25_daily.csv` |
| 已踢无aave soft8出场 | 25年10月 | 979.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_oct25_daily.csv` |
| 已踢无aave soft8出场 | 25年11月 | 460.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_nov25_daily.csv` |
| 已踢无aave soft8出场 | 25年12月 | 551.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_dec25_daily.csv` |
| 已踢无aave soft8出场 | 26年1月 | 1512.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_jan26_daily.csv` |
| 已踢无aave soft8出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_feb26_daily.csv` |
| 已踢无aave soft8出场 | 26年3月 | 593.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_mar26_daily.csv` |
| 已踢无aave soft8出场 | 26年4月 | 1240.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_apr26_daily.csv` |
| 已踢无aave soft8出场 | 26年5月 | 1345.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_may26_daily.csv` |
| 已踢无aave soft8出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_jun26_daily.csv` |
| 已踢无aave soft8出场 | 26年7月 | 819.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_jul26_daily.csv` |
| 已踢无aave soft8出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_aug26_daily.csv` |
| 已踢无aave soft8出场 | 26年9月 | 593.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_wifseed_sep26_daily.csv` |
| 已踢无wif过程出场 | 25年1月 | 616.5 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_jan25_daily.csv` |
| 已踢无wif过程出场 | 25年2月 | 618.3 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_feb25_daily.csv` |
| 已踢无wif过程出场 | 25年3月 | 339.9 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_mar25_daily.csv` |
| 已踢无wif过程出场 | 25年4月 | 847.1 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_apr25_daily.csv` |
| 已踢无wif过程出场 | 25年5月 | 444.2 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_may25_daily.csv` |
| 已踢无wif过程出场 | 25年6月 | 722.9 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_jun25_daily.csv` |
| 已踢无wif过程出场 | 25年7月 | 1592.8 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_jul25_daily.csv` |
| 已踢无wif过程出场 | 25年8月 | 280.2 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_aug25_daily.csv` |
| 已踢无wif过程出场 | 25年9月 | 420.8 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_sep25_daily.csv` |
| 已踢无wif过程出场 | 25年10月 | 979.2 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_oct25_daily.csv` |
| 已踢无wif过程出场 | 25年11月 | 418.2 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_nov25_daily.csv` |
| 已踢无wif过程出场 | 25年12月 | 551.8 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_dec25_daily.csv` |
| 已踢无wif过程出场 | 26年1月 | 1512.0 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_jan26_daily.csv` |
| 已踢无wif过程出场 | 26年2月 | 465.8 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_feb26_daily.csv` |
| 已踢无wif过程出场 | 26年3月 | 593.0 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_mar26_daily.csv` |
| 已踢无wif过程出场 | 26年4月 | 1145.1 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_apr26_daily.csv` |
| 已踢无wif过程出场 | 26年5月 | 1345.4 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_may26_daily.csv` |
| 已踢无wif过程出场 | 26年6月 | 1520.4 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_jun26_daily.csv` |
| 已踢无wif过程出场 | 26年7月 | 789.9 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_jul26_daily.csv` |
| 已踢无wif过程出场 | 26年8月 | 442.2 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_aug26_daily.csv` |
| 已踢无wif过程出场 | 26年9月 | 593.4 | `runs\bt_flows\F_overnight_A_bj01_sm_slv06_act10p70_sep26_daily.csv` |
| 已踢无act10过程出场 | 25年1月 | 524.7 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_jan25_daily.csv` |
| 已踢无act10过程出场 | 25年2月 | 658.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_feb25_daily.csv` |
| 已踢无act10过程出场 | 25年3月 | 339.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_mar25_daily.csv` |
| 已踢无act10过程出场 | 25年4月 | 847.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_apr25_daily.csv` |
| 已踢无act10过程出场 | 25年5月 | 504.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_may25_daily.csv` |
| 已踢无act10过程出场 | 25年6月 | 677.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_jun25_daily.csv` |
| 已踢无act10过程出场 | 25年7月 | 1592.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_jul25_daily.csv` |
| 已踢无act10过程出场 | 25年8月 | 280.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_aug25_daily.csv` |
| 已踢无act10过程出场 | 25年9月 | 420.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_sep25_daily.csv` |
| 已踢无act10过程出场 | 25年10月 | 970.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_oct25_daily.csv` |
| 已踢无act10过程出场 | 25年11月 | 418.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_nov25_daily.csv` |
| 已踢无act10过程出场 | 25年12月 | 551.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_dec25_daily.csv` |
| 已踢无act10过程出场 | 26年1月 | 1512.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_jan26_daily.csv` |
| 已踢无act10过程出场 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_feb26_daily.csv` |
| 已踢无act10过程出场 | 26年3月 | 593.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_mar26_daily.csv` |
| 已踢无act10过程出场 | 26年4月 | 1145.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_apr26_daily.csv` |
| 已踢无act10过程出场 | 26年5月 | 1345.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_may26_daily.csv` |
| 已踢无act10过程出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_jun26_daily.csv` |
| 已踢无act10过程出场 | 26年7月 | 659.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_jul26_daily.csv` |
| 已踢无act10过程出场 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_aug26_daily.csv` |
| 已踢无act10过程出场 | 26年9月 | 593.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_fade3_sep26_daily.csv` |
| 已踢无2小时不回头 | 25年1月 | 468.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_jan25_daily.csv` |
| 已踢无2小时不回头 | 25年2月 | 658.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_feb25_daily.csv` |
| 已踢无2小时不回头 | 25年3月 | 339.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_mar25_daily.csv` |
| 已踢无2小时不回头 | 25年4月 | 847.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_apr25_daily.csv` |
| 已踢无2小时不回头 | 25年5月 | 504.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_may25_daily.csv` |
| 已踢无2小时不回头 | 25年6月 | 677.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_jun25_daily.csv` |
| 已踢无2小时不回头 | 25年7月 | 1592.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_jul25_daily.csv` |
| 已踢无2小时不回头 | 25年8月 | 280.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_aug25_daily.csv` |
| 已踢无2小时不回头 | 25年9月 | 420.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_sep25_daily.csv` |
| 已踢无2小时不回头 | 25年10月 | 970.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_oct25_daily.csv` |
| 已踢无2小时不回头 | 25年11月 | 418.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_nov25_daily.csv` |
| 已踢无2小时不回头 | 25年12月 | 530.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_dec25_daily.csv` |
| 已踢无2小时不回头 | 26年1月 | 1512.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_jan26_daily.csv` |
| 已踢无2小时不回头 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_feb26_daily.csv` |
| 已踢无2小时不回头 | 26年3月 | 593.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_mar26_daily.csv` |
| 已踢无2小时不回头 | 26年4月 | 1145.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_apr26_daily.csv` |
| 已踢无2小时不回头 | 26年5月 | 1345.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_may26_daily.csv` |
| 已踢无2小时不回头 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_jun26_daily.csv` |
| 已踢无2小时不回头 | 26年7月 | 659.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_jul26_daily.csv` |
| 已踢无2小时不回头 | 26年8月 | 442.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_aug26_daily.csv` |
| 已踢无2小时不回头 | 26年9月 | 593.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_park4_sep26_daily.csv` |
| 已踢无4小时早段高点 | 25年1月 | 318.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_jan25_daily.csv` |
| 已踢无4小时早段高点 | 25年2月 | 658.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_feb25_daily.csv` |
| 已踢无4小时早段高点 | 25年3月 | 298.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_mar25_daily.csv` |
| 已踢无4小时早段高点 | 25年4月 | 847.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_apr25_daily.csv` |
| 已踢无4小时早段高点 | 25年5月 | 504.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_may25_daily.csv` |
| 已踢无4小时早段高点 | 25年6月 | 677.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_jun25_daily.csv` |
| 已踢无4小时早段高点 | 25年7月 | 1592.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_jul25_daily.csv` |
| 已踢无4小时早段高点 | 25年8月 | 263.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_aug25_daily.csv` |
| 已踢无4小时早段高点 | 25年9月 | 352.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_sep25_daily.csv` |
| 已踢无4小时早段高点 | 25年10月 | 970.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_oct25_daily.csv` |
| 已踢无4小时早段高点 | 25年11月 | 418.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_nov25_daily.csv` |
| 已踢无4小时早段高点 | 25年12月 | 530.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_dec25_daily.csv` |
| 已踢无4小时早段高点 | 26年1月 | 1512.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_jan26_daily.csv` |
| 已踢无4小时早段高点 | 26年2月 | 465.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_feb26_daily.csv` |
| 已踢无4小时早段高点 | 26年3月 | 593.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_mar26_daily.csv` |
| 已踢无4小时早段高点 | 26年4月 | 1145.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_apr26_daily.csv` |
| 已踢无4小时早段高点 | 26年5月 | 1345.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_may26_daily.csv` |
| 已踢无4小时早段高点 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_jun26_daily.csv` |
| 已踢无4小时早段高点 | 26年7月 | 659.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_jul26_daily.csv` |
| 已踢无4小时早段高点 | 26年8月 | 564.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_aug26_daily.csv` |
| 已踢无4小时早段高点 | 26年9月 | 593.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_vh_sep26_daily.csv` |
| 已踢无vh出场 | 25年1月 | 228.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_jan25_daily.csv` |
| 已踢无vh出场 | 25年2月 | 658.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_feb25_daily.csv` |
| 已踢无vh出场 | 25年3月 | 298.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_mar25_daily.csv` |
| 已踢无vh出场 | 25年4月 | 847.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_apr25_daily.csv` |
| 已踢无vh出场 | 25年5月 | 480.0 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_may25_daily.csv` |
| 已踢无vh出场 | 25年6月 | 674.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_jun25_daily.csv` |
| 已踢无vh出场 | 25年7月 | 1592.8 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_jul25_daily.csv` |
| 已踢无vh出场 | 25年8月 | 263.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aug25_daily.csv` |
| 已踢无vh出场 | 25年9月 | 352.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_sep25_daily.csv` |
| 已踢无vh出场 | 25年10月 | 970.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_oct25_daily.csv` |
| 已踢无vh出场 | 25年11月 | 418.2 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_nov25_daily.csv` |
| 已踢无vh出场 | 25年12月 | 530.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_dec25_daily.csv` |
| 已踢无vh出场 | 26年1月 | 1265.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_jan26_daily.csv` |
| 已踢无vh出场 | 26年2月 | 495.6 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_feb26_daily.csv` |
| 已踢无vh出场 | 26年3月 | 504.9 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_mar26_daily.csv` |
| 已踢无vh出场 | 26年4月 | 1145.1 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_apr26_daily.csv` |
| 已踢无vh出场 | 26年5月 | 1345.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_may26_daily.csv` |
| 已踢无vh出场 | 26年6月 | 1520.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_jun26_daily.csv` |
| 已踢无vh出场 | 26年7月 | 659.5 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_jul26_daily.csv` |
| 已踢无vh出场 | 26年8月 | 564.4 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_aug26_daily.csv` |
| 已踢无vh出场 | 26年9月 | 603.3 | `runs/bt_flows/F_overnight_A_bj01_sm_slv06_sep26_daily.csv` |
| 已踢无保险柜 | 25年10月 | 931.5 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_oct25_daily.csv` |
| 已踢无保险柜 | 25年11月 | 373.2 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_nov25_daily.csv` |
| 已踢无保险柜 | 25年12月 | 471.0 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_dec25_daily.csv` |
| 已踢无保险柜 | 26年1月 | 1303.7 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_jan26_daily.csv` |
| 已踢无保险柜 | 26年2月 | 492.1 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_feb26_daily.csv` |
| 已踢无保险柜 | 26年3月 | 464.0 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_mar26_daily.csv` |
| 已踢无保险柜 | 26年4月 | 1261.7 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_apr26_daily.csv` |
| 已踢无保险柜 | 26年5月 | 1464.1 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_may26_daily.csv` |
| 已踢无保险柜 | 26年6月 | 1708.3 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_jun26_daily.csv` |
| 已踢无保险柜 | 26年7月 | 612.6 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_jul26_daily.csv` |
| 已踢无保险柜 | 26年8月 | 526.4 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_aug26_daily.csv` |
| 已踢无保险柜 | 26年9月 | 574.4 | `runs/bt_flows/F_overnight_A_bj01_sm_h60_sep26_daily.csv` |
| 已踢无h60提前平 | 25年10月 | 784.8 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_oct25_daily.csv` |
| 已踢无h60提前平 | 25年11月 | 360.3 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_nov25_daily.csv` |
| 已踢无h60提前平 | 25年12月 | 636.4 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_dec25_daily.csv` |
| 已踢无h60提前平 | 26年1月 | 1303.7 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_jan26_daily.csv` |
| 已踢无h60提前平 | 26年2月 | 343.5 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_feb26_daily.csv` |
| 已踢无h60提前平 | 26年3月 | 457.1 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_mar26_daily.csv` |
| 已踢无h60提前平 | 26年4月 | 1213.6 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_apr26_daily.csv` |
| 已踢无h60提前平 | 26年5月 | 1263.1 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_may26_daily.csv` |
| 已踢无h60提前平 | 26年6月 | 1502.8 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_jun26_daily.csv` |
| 已踢无h60提前平 | 26年7月 | 612.6 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_jul26_daily.csv` |
| 已踢无h60提前平 | 26年8月 | 476.9 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_aug26_daily.csv` |
| 已踢无h60提前平 | 26年9月 | 574.4 | `runs/bt_flows/F_overnight_A_bj01_sm_nof30_sep26_daily.csv` |
| 已踢nocarry关跨天carry | 25年7月 | 1068.3 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_jul25_daily.csv` |
| 已踢nocarry关跨天carry | 25年8月 | 297.5 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_aug25_daily.csv` |
| 已踢nocarry关跨天carry | 25年9月 | 431.7 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_sep25_daily.csv` |
| 已踢nocarry关跨天carry | 25年10月 | 2831.9 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_oct25_daily.csv` |
| 已踢nocarry关跨天carry | 25年11月 | 441.8 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_nov25_daily.csv` |
| 已踢nocarry关跨天carry | 25年12月 | 741.2 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_dec25_daily.csv` |
| 已踢nocarry关跨天carry | 26年1月 | 1344.5 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_jan26_daily.csv` |
| 已踢nocarry关跨天carry | 26年2月 | 681.3 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_feb26_daily.csv` |
| 已踢nocarry关跨天carry | 26年3月 | 463.4 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_mar26_daily.csv` |
| 已踢nocarry关跨天carry | 26年4月 | 3801.7 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_apr26_daily.csv` |
| 已踢nocarry关跨天carry | 26年5月 | 1320.7 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_may26_daily.csv` |
| 已踢nocarry关跨天carry | 26年6月 | 2765.8 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_jun26_daily.csv` |
| 已踢nocarry关跨天carry | 26年7月 | 526.9 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_jul26_daily.csv` |
| 已踢nocarry关跨天carry | 26年8月 | 817.3 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_aug26_daily.csv` |
| 已踢nocarry关跨天carry | 26年9月 | 468.1 | `runs/bt_flows/F_overnight_A_bj01_abl_nocarry_sep26_daily.csv` |
| 已踢dd6L08无sm08L | 25年10月 | 2874.8 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_oct25_daily.csv` |
| 已踢dd6L08无sm08L | 25年11月 | 250.1 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_nov25_daily.csv` |
| 已踢dd6L08无sm08L | 25年12月 | 681.5 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_dec25_daily.csv` |
| 已踢dd6L08无sm08L | 26年1月 | 1209.8 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_jan26_daily.csv` |
| 已踢dd6L08无sm08L | 26年2月 | 555.2 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_feb26_daily.csv` |
| 已踢dd6L08无sm08L | 26年3月 | 343.2 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_mar26_daily.csv` |
| 已踢dd6L08无sm08L | 26年4月 | 2365.4 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_apr26_daily.csv` |
| 已踢dd6L08无sm08L | 26年5月 | 1127.1 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_may26_daily.csv` |
| 已踢dd6L08无sm08L | 26年6月 | 2208.4 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_jun26_daily.csv` |
| 已踢dd6L08无sm08L | 26年7月 | 852.7 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_jul26_daily.csv` |
| 已踢dd6L08无sm08L | 26年8月 | 1074.9 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_aug26_daily.csv` |
| 已踢dd6L08无sm08L | 26年9月 | 811.8 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6L08_sep26_daily.csv` |
| 已踢hold15多侧回撤10% | 25年10月 | 2270.1 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_oct25_daily.csv` |
| 已踢hold15多侧回撤10% | 25年11月 | 250.0 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_nov25_daily.csv` |
| 已踢hold15多侧回撤10% | 25年12月 | 777.3 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_dec25_daily.csv` |
| 已踢hold15多侧回撤10% | 26年1月 | 1101.3 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_jan26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年2月 | 480.1 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_feb26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年3月 | 314.6 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_mar26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年4月 | 2941.6 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_apr26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年5月 | 1395.7 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_may26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年6月 | 2128.8 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_jun26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年7月 | 852.7 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_jul26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年8月 | 1074.9 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_aug26_daily.csv` |
| 已踢hold15多侧回撤10% | 26年9月 | 816.9 | `runs/bt_flows/F_overnight_A_bj01_dt_hold15_sep26_daily.csv` |
| 已踢nopad关对面补位 | 26年1月 | 1247.1 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_jan26_daily.csv` |
| 已踢nopad关对面补位 | 26年2月 | 527.0 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_feb26_daily.csv` |
| 已踢nopad关对面补位 | 26年3月 | 256.3 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_mar26_daily.csv` |
| 已踢nopad关对面补位 | 26年4月 | 3029.0 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_apr26_daily.csv` |
| 已踢nopad关对面补位 | 26年5月 | 1128.2 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_may26_daily.csv` |
| 已踢nopad关对面补位 | 26年6月 | 2205.0 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_jun26_daily.csv` |
| 已踢nopad关对面补位 | 26年7月 | 765.2 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_jul26_daily.csv` |
| 已踢nopad关对面补位 | 26年8月 | 1618.0 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_aug26_daily.csv` |
| 已踢nopad关对面补位 | 26年9月 | 603.7 | `runs/bt_flows/F_overnight_A_bj01_h15_nopad_sep26_daily.csv` |
| 已踢dd6b无hold15 | 26年1月 | 1138.1 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_jan26_daily.csv` |
| 已踢dd6b无hold15 | 26年2月 | 497.5 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_feb26_daily.csv` |
| 已踢dd6b无hold15 | 26年3月 | 313.3 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_mar26_daily.csv` |
| 已踢dd6b无hold15 | 26年4月 | 5892.1 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_apr26_daily.csv` |
| 已踢dd6b无hold15 | 26年5月 | 1334.4 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_may26_daily.csv` |
| 已踢dd6b无hold15 | 26年6月 | 1719.5 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_jun26_daily.csv` |
| 已踢dd6b无hold15 | 26年7月 | 950.6 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_jul26_daily.csv` |
| 已踢dd6b无hold15 | 26年8月 | 560.5 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_aug26_daily.csv` |
| 已踢dd6b无hold15 | 26年9月 | 1522.5 | `runs/bt_flows/F_overnight_A_bj01_dd6_dd6b_sep26_daily.csv` |
| 已踢d20无dd6 | 26年1月 | 1163.8 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_jan26_daily.csv` |
| 已踢d20无dd6 | 26年2月 | 179.7 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_feb26_daily.csv` |
| 已踢d20无dd6 | 26年3月 | 337.7 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_mar26_daily.csv` |
| 已踢d20无dd6 | 26年4月 | 5166.0 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_apr26_daily.csv` |
| 已踢d20无dd6 | 26年5月 | 2122.5 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_may26_daily.csv` |
| 已踢d20无dd6 | 26年6月 | 1658.7 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_jun26_daily.csv` |
| 已踢d20无dd6 | 26年7月 | 967.5 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_jul26_daily.csv` |
| 已踢d20无dd6 | 26年8月 | 492.4 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_aug26_daily.csv` |
| 已踢d20无dd6 | 26年9月 | 1290.9 | `runs/bt_flows/F_overnight_A_bj01_dom_d20_sep26_daily.csv` |
| 已踢blag403无dom2 | 26年1月 | 259.4 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_jan26_daily.csv` |
| 已踢blag403无dom2 | 26年2月 | 94.8 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_feb26_daily.csv` |
| 已踢blag403无dom2 | 26年3月 | 508.2 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_mar26_daily.csv` |
| 已踢blag403无dom2 | 26年4月 | 5534.0 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_apr26_daily.csv` |
| 已踢blag403无dom2 | 26年5月 | 2067.8 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_may26_daily.csv` |
| 已踢blag403无dom2 | 26年6月 | 1262.0 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_jun26_daily.csv` |
| 已踢blag403无dom2 | 26年7月 | 730.6 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_jul26_daily.csv` |
| 已踢blag403无dom2 | 26年8月 | 336.3 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_aug26_daily.csv` |
| 已踢blag403无dom2 | 26年9月 | 882.5 | `runs/bt_flows/F_overnight_A_bj01_bln_blag4_03_sep26_daily.csv` |
| 已踢mild_thin无blag | 26年9月 | 592.2 | `runs/bt_flows/F_overnight_A_bj01_c1h1_mild_thin_sep26_daily.csv` |
| 已踢bare+c1h1对照 | 26年9月 | 332.7 | `runs/bt_flows/F_overnight_A_bj01_c1h1_bare_sep26_daily.csv` |
| 已踢head1双跳 | 26年1月 | 89.5 | `runs/bt_flows/F_overnight_A_bj01_head1_jan26_daily.csv` |
| 已踢head1双跳 | 26年2月 | 1265.4 | `runs/bt_flows/F_overnight_A_bj01_head1_feb26_daily.csv` |
| 已踢head1双跳 | 26年3月 | 867.2 | `runs/bt_flows/F_overnight_A_bj01_head1_mar26_daily.csv` |
| 已踢head1双跳 | 26年4月 | 1037.2 | `runs/bt_flows/F_overnight_A_bj01_head1_apr26_daily.csv` |
| 已踢head1双跳 | 26年5月 | 246.1 | `runs/bt_flows/F_overnight_A_bj01_head1_may26_daily.csv` |
| 已踢head1双跳 | 26年6月 | 579.6 | `runs/bt_flows/F_overnight_A_bj01_head1_jun26_daily.csv` |
| 已踢head1双跳 | 26年7月 | 837.5 | `runs/bt_flows/F_overnight_A_bj01_head1_jul26_daily.csv` |
| 已踢head1双跳 | 26年8月 | 849.9 | `runs/bt_flows/F_overnight_A_bj01_head1_aug26_daily.csv` |
| 已踢head1双跳 | 26年9月 | 245.8 | `runs/bt_flows/F_overnight_A_bj01_head1_sep26_daily.csv` |
| 已踢峰停60+禁H1div | 26年1月 | 162.8 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_jan26_daily.csv` |
| 已踢峰停60+禁H1div | 26年2月 | 1342.5 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_feb26_daily.csv` |
| 已踢峰停60+禁H1div | 26年3月 | 731.5 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_mar26_daily.csv` |
| 已踢峰停60+禁H1div | 26年4月 | 981.6 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_apr26_daily.csv` |
| 已踢峰停60+禁H1div | 26年5月 | 256.9 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_may26_daily.csv` |
| 已踢峰停60+禁H1div | 26年6月 | 592.4 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_jun26_daily.csv` |
| 已踢峰停60+禁H1div | 26年7月 | 488.9 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_jul26_daily.csv` |
| 已踢峰停60+禁H1div | 26年8月 | 776.8 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_aug26_daily.csv` |
| 已踢峰停60+禁H1div | 26年9月 | 149.5 | `runs/bt_flows/F_overnight_A_bj01_ps60_h1div_sep26_daily.csv` |
| 已踢峰停60 | 26年1月 | 177.2 | `runs/bt_flows/F_overnight_A_bj01_ps60_jan26_daily.csv` |
| 已踢峰停60 | 26年2月 | 4073.5 | `runs/bt_flows/F_overnight_A_bj01_ps60_feb26_daily.csv` |
| 已踢峰停60 | 26年3月 | 1596.0 | `runs/bt_flows/F_overnight_A_bj01_ps60_mar26_daily.csv` |
| 已踢峰停60 | 26年4月 | 3036.6 | `runs/bt_flows/F_overnight_A_bj01_ps60_apr26_daily.csv` |
| 已踢峰停60 | 26年5月 | 500.8 | `runs/bt_flows/F_overnight_A_bj01_ps60_may26_daily.csv` |
| 已踢峰停60 | 26年6月 | 2231.0 | `runs/bt_flows/F_overnight_A_bj01_ps60_jun26_daily.csv` |
| 已踢峰停60 | 26年7月 | 717.5 | `runs/bt_flows/F_overnight_A_bj01_ps60_jul26_daily.csv` |
| 已踢峰停60 | 26年8月 | 1730.1 | `runs/bt_flows/F_overnight_A_bj01_ps60_aug26_daily.csv` |
| 已踢劣优0.3 | 26年1月 | 178.6 | `runs/bt_flows/F_overnight_A_bj01_mm03_jan26_daily.csv` |
| 已踢劣优0.3 | 26年2月 | 2755.8 | `runs/bt_flows/F_overnight_A_bj01_mm03_feb26_daily.csv` |
| 已踢劣优0.3 | 26年3月 | 1948.2 | `runs/bt_flows/F_overnight_A_bj01_mm03_mar26_daily.csv` |
| 已踢劣优0.3 | 26年4月 | 2495.7 | `runs/bt_flows/F_overnight_A_bj01_mm03_apr26_daily.csv` |
| 已踢劣优0.3 | 26年5月 | 361.8 | `runs/bt_flows/F_overnight_A_bj01_mm03_may26_daily.csv` |
| 已踢劣优0.3 | 26年6月 | 891.9 | `runs/bt_flows/F_overnight_A_bj01_mm03_jun26_daily.csv` |
| 已踢劣优0.3 | 26年7月 | 612.3 | `runs/bt_flows/F_overnight_A_bj01_mm03_jul26_daily.csv` |
| 已踢劣优0.3 | 26年8月 | 1482.3 | `runs/bt_flows/F_overnight_A_bj01_mm03_aug26_daily.csv` |
| 已踢开板对照 | 26年1月 | 81.9 | `runs/bt_flows/F_overnight_A_bj01_head1_jan26_daily.csv` |
| 已踢开板对照 | 26年2月 | 1315.3 | `runs/bt_flows/F_overnight_A_bj01_head1_feb26_daily.csv` |
| 已踢开板对照 | 26年3月 | 648.8 | `runs/bt_flows/F_overnight_A_bj01_head1_mar26_daily.csv` |
| 已踢开板对照 | 26年4月 | 1037.2 | `runs/bt_flows/F_overnight_A_bj01_head1_apr26_daily.csv` |
| 已踢开板对照 | 26年5月 | 246.6 | `runs/bt_flows/F_overnight_A_bj01_head1_may26_daily.csv` |
| 已踢开板对照 | 26年6月 | 552.6 | `runs/bt_flows/F_overnight_A_bj01_head1_jun26_daily.csv` |
| 已踢开板对照 | 26年7月 | 837.5 | `runs/bt_flows/F_overnight_A_bj01_head1_jul26_daily.csv` |
| 已踢开板对照 | 26年8月 | 892.7 | `runs/bt_flows/F_overnight_A_bj01_aug26_daily.csv` |
| 打板基线连续年 | 25年10月 | 947.7 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 25年11月 | 915.4 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 25年12月 | 1336.7 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年1月 | 3438.7 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年2月 | 3462.5 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年3月 | 4263.9 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年4月 | 8829.5 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年5月 | 12806.0 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年6月 | 26702.9 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年7月 | 41912.8 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年8月 | 35906.4 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |
| 打板基线连续年 | 26年9月 | 39139.3 | `runs/bt_flows/F_probe_bj01_cap_sleeve06_cont_oct25_sep26.json` |

