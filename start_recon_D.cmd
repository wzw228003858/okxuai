@echo off
cd /d "%~dp0"
set PYTHONUNBUFFERED=1
set PYTHONPATH=%~dp0src;%~dp0scripts
set BT_SKIP_UNIVERSE_SYNC=1
set BT_HOLD_GATE=1m
set RECON_BOOK=D
set RECON_BOOKS=D
set RECON_INDEPENDENT=1
set RECON_LAG_SEC=300
set RECON_LOOP_SEC=300
REM D 打板基线独立对账：首轮 day→asof 冷启动 seed=500；之后 ckpt 增量续跑
python scripts\_live_bt_reconcile_flip05.py --loop --book D --account D_wzwzh --independent --lag-sec 300 --interval 300
