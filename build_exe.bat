@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === OKXUAI build exe ===

python -c "import PyInstaller" 2>nul
if errorlevel 1 (
  echo install deps...
  python -m pip install -r requirements.txt pyinstaller
)

echo clean...
if exist build rmdir /s /q build
if exist dist\OKXUAI.exe del /f /q dist\OKXUAI.exe

echo pyinstaller...
python -m PyInstaller --noconfirm --clean OKXUAI.spec
if errorlevel 1 (
  echo BUILD FAILED
  if /I not "%OKXUAI_NOPAUSE%"=="1" pause
  exit /b 1
)

echo assemble release...
if not exist dist\release mkdir dist\release
if not exist dist\release\runs mkdir dist\release\runs
if not exist dist\release\scripts mkdir dist\release\scripts
copy /Y dist\OKXUAI.exe dist\release\ >nul
copy /Y .env.example dist\release\ >nul
copy /Y deploy\BOARD_LIVE_README.txt dist\release\README.txt >nul
if not exist dist\release\accounts mkdir dist\release\accounts
if exist accounts\README.txt copy /Y accounts\README.txt dist\release\accounts\ >nul
if exist accounts\_example.env copy /Y accounts\_example.env dist\release\accounts\ >nul
if exist runs\recommend_box_dense_tp6.json copy /Y runs\recommend_box_dense_tp6.json dist\release\runs\ >nul
if exist runs\recommend_box_overlay.json copy /Y runs\recommend_box_overlay.json dist\release\runs\ >nul
if exist runs\recommend_F_flip05_trail.json copy /Y runs\recommend_F_flip05_trail.json dist\release\runs\ >nul
if exist runs\deny_useless_like.json copy /Y runs\deny_useless_like.json dist\release\runs\ >nul
if exist runs\universe_wf_deny.json copy /Y runs\universe_wf_deny.json dist\release\runs\ >nul
if exist runs\universe_wf_allow.json copy /Y runs\universe_wf_allow.json dist\release\runs\ >nul
if exist scripts\run_live_board_multi.py copy /Y scripts\run_live_board_multi.py dist\release\scripts\ >nul
if exist scripts\run_live_board_crush.py copy /Y scripts\run_live_board_crush.py dist\release\scripts\ >nul
if not exist dist\release\web mkdir dist\release\web
if exist web\chart.html copy /Y web\chart.html dist\release\web\ >nul
if exist web\chart.html copy /Y web\chart.html dist\release\ >nul
if exist .env copy /Y .env dist\ >nul

set OKXUAI_VER=0.5.136
set ZIP=dist\OKXUAI-v%OKXUAI_VER%-win64.zip
if exist "%ZIP%" del /f /q "%ZIP%"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\release\*' -DestinationPath '%ZIP%' -CompressionLevel Optimal"

echo.
echo DONE
echo exe: %cd%\dist\OKXUAI.exe
echo zip: %cd%\%ZIP%
echo run: double-click OKXUAI.exe  (or OKXUAI.exe --live-board)
echo.
if /I not "%OKXUAI_NOPAUSE%"=="1" pause
