@echo off
cd /d "%~dp0"
if not exist runs\logs mkdir runs\logs
set PYTHONUNBUFFERED=1
set PYTHONPATH=%~dp0src;%~dp0scripts
REM 0/1 real place_order; other hours: same freeze→pick→fire path, SIM no-send (recon timing)
set D_SIM_ORDER_HOUR=all
python scripts\run_live_D.py
