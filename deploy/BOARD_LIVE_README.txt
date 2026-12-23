OKXUAI 打榜 Crush flip05 · 实盘包 v0.5.136

策略
- 默认包 recommend_F_flip05_trail.json：全天 8 仓 · 日流翻多（BTC 前日>0.5%做多涨幅/否则做空跌幅）· 无固定 TP · trail 臂3%/距0.5% + 硬 SL10% · 1H 开盘榜 lookback 6h · 无窗 · 复利 equity×0.95/8
- F_sl10（TP3%/SL10% 只做空）已退役；备份见 runs/_retired_F_sl10/
- v0.5.136：EXE/图表默认切 flip05 trail（日流+追踪止损文案与包）
- v0.5.135：开仓前强制拉 instruments 补 listTime；未知 listTime 按未满龄拦截（修新币如 FLOCK 漏开）
- v0.5.134：止盈单笔限价（不再分片梯）、账号间不错价；重启/轮询自动把多片收成一单；min_vol 回 20M
- v0.5.133：假上榜对照优先读上一小时 ticker 冻榜盘（修图表误标假榜；与实盘 displace warmup 对齐）
- v0.5.132：修复 board=None 时 board_px UnboundLocalError（注释吞代码）导致 tick 中断
- v0.5.131：冻榜落盘优先恢复（重启不重拉）；整点立刻冻；图表与实盘共用 freeze_cache；榜单按冻幅排序；deny 判定修复
- v0.5.130：min_vol 成交额门控；USDT≈volCcy24h×mid(open24h,last)；图表展示未过门槛币/未冻对照
- v0.5.129：末8分钟硬拦（关 soft Top5）；缺价用上次 last 不挡冻榜开单；图表缺价重试+回填
- v0.5.128：ticker 冻榜盘恢复 / USDT 成交额口径等
- v0.5.127：日熔断 17% 改为相对 BJ 日内峰值 totalEq 回撤（非日初）；不跨日可解冻
- v0.5.126：TP 限价梯 / SL 交易所条件单市价；poll 可重挂保护单
- v0.5.71：图表秒开 — /api/board 不再阻塞；低配跳过假上榜全市场扫；K线库改为本地 vendor（不依赖 unpkg）

低配建议
- 优先 OKXUAI.exe --live-board
- 图表：启动后点「打开浏览器」访问提示的 http://127.0.0.1:端口/
- 榜单首次可能显示「加载中」十几秒（拉 ticker），页面本身应立刻出来

启动
1. 双击 OKXUAI.exe → 启动图表 → 启动实盘
无界面：OKXUAI.exe --live-board
注意：必须保留 scripts\run_live_board_multi.py
