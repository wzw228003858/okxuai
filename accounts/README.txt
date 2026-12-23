统一实盘（默认多账号）
====================

A / C / D 独立程序（一书一进程，书内多号）
------------------------------------
A（明星 a5g05_cs2_mfb10 / ugl_dom）:
  accounts/A.env   accounts/A2.env   accounts/A_xxx.env
  → python scripts/run_live_A.py  或  start_A.cmd（若有）
  图表: start_chart_A.cmd → http://127.0.0.1:8766
  锁: runs/live_board_A.lock
  状态: runs/accounts/A/ 、runs/accounts/A2/ …

C（明星 t03_a7g15）——实盘已踢，仅保留 recommend/台账:
  accounts/C.env …
  → python scripts/run_live_C.py（会拒绝启动）

D（打板基线 bj01峰停60+禁H1div）:
  accounts/D.env   accounts/D_xxx.env（勿与 A/C 同钥；见 D.env.example）
  → python scripts/run_live_D.py  或  start_D.cmd
  图表: start_chart_D.cmd → http://127.0.0.1:8767
  锁: runs/live_board_D.lock
  状态: runs/accounts/D/ …

规则
----
- 文件名：以 A / C / D 开头，后面为空 / 数字 / _ / - / .
- 同书多号 = 不同 OKX_API_KEY；跨书也不能同钥
- 不要用 accounts/default.env
- 对齐检查: python scripts/_check_live_AC_parity.py

旧 flip05 multi（同策略扫全部 *.env）
------------------------------------
OKXUAI.exe →「启动实盘」/ run_live_board_multi.py
与 A/C 书进程分开，不要混开同 API。
