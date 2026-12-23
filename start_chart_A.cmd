@echo off
cd /d "%~dp0"
set PYTHONUNBUFFERED=1
set PYTHONPATH=%~dp0src;%~dp0scripts
set CHART_BOOK=A
python -c "from okxuai.chart_server import run_forever; run_forever(port=8766)"
