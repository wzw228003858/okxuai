OKXUAI Windows 服务器部署（exe）v0.3.0

1. 解压到任意目录，例如 C:\okxuai\
2. 复制 .env.example 为 .env，填入实盘 API：
   OKX_MODE=live
   CONFIRM_LIVE=yes
   OKX_API_KEY / SECRET / PASSPHRASE
   LEVER=20
   MAX_MARGIN_USDT=300
   INST_ID=XAU-USDT-SWAP
3. OKX 后台把 API Key 绑定本机公网 IP；确认有「合约交易」权限
4. 启动：
   - 图表+GUI：双击 OKXUAI.exe
   - 仅实盘循环（推荐服务器）：双击 start_live.bat
     或命令行：OKXUAI.exe --live
5. 日志/状态在同目录：
   runs\live_box_dense.log
   runs\live_box_dense_latest.json
   runs\live_preflight_latest.json
   okxuai_boot.log

策略（v0.3）：
- 密集箱摩擦：TP=10，edge=0.35，最多 3 档（xd* 单）
- Overlay：SMA 趋势箱再叠 0.5 档摆动（xo* 单）；可用环境变量关闭见下
- 破箱：撤单 + 平仓 + 交易所 SL
- 检测只用已收盘 1H K 线；单实例锁防双开
- 仓位按 MAX_MARGIN_USDT×杠杆÷档数 自动计算（与回测对齐）

关闭 Overlay（仅密集）：
  启动前 set OKXUAI_NO_OVERLAY=1
  或改 runs\recommend_box_overlay.json 里 overlay 相关参数后用脚本跑

停止：Ctrl+C 或结束 OKXUAI.exe 进程。
