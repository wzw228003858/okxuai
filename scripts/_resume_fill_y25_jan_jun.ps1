# Resume 2025 candle fill. DONE: 2025-05..12. Remaining: 2025-01..04.
# Workers 20 (user 2026-10-06). Already-covered insts SKIP.
$ErrorActionPreference = "Continue"
Set-Location D:\okxuai
$env:FILL_WORKERS = "20"
$env:FILL_PAUSE = "0.06"
$env:FILL_COVER = "0.95"
$env:PYTHONUNBUFFERED = "1"
$env:PYTHONPATH = "D:\okxuai\scripts;D:\okxuai\src"
$env:PYTHONIOENCODING = "utf-8"

$months = @(
  @{ start = "2025-04-01"; end = "2025-05-01"; tag = "apr" },
  @{ start = "2025-03-01"; end = "2025-04-01"; tag = "mar" },
  @{ start = "2025-02-01"; end = "2025-03-01"; tag = "feb" },
  @{ start = "2025-01-01"; end = "2025-02-01"; tag = "jan" }
)

$console = "D:\okxuai\runs\bt_flows\F_fill_y25_remain_jan_jun_console.log"
"START remain 2025-01..04 workers=20 at $(Get-Date -Format o)" | Tee-Object -FilePath $console -Append

foreach ($m in $months) {
  $log = "D:\okxuai\runs\bt_flows\F_fill_y25_$($m.tag)_d_candles.log"
  $env:FILL_LOG = $log
  $banner = "==== $($m.tag) $($m.start)..$($m.end) log=$log ===="
  $banner | Tee-Object -FilePath $console -Append
  python -u scripts\_fill_jan24_candles.py --bars 1H,1m --no-refresh-universe --start $m.start --end $m.end --workers 20 2>&1 |
    Tee-Object -FilePath $console -Append
  $ec = $LASTEXITCODE
  "DONE $($m.tag) exit=$ec" | Tee-Object -FilePath $console -Append
  if ($ec -ne 0) {
    "FAIL $($m.tag) exit=$ec — continue next month" | Tee-Object -FilePath $console -Append
  }
}
"ALL remain 2025-01..04 finished at $(Get-Date -Format o)" | Tee-Object -FilePath $console -Append
