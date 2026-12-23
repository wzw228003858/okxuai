# Watch living Sep/Oct/Nov daily equity CSVs.
$ErrorActionPreference = "SilentlyContinue"
$dir = "D:\okxuai\runs\bt_flows"
$pat = "F_flip05_sl10_stars_living_son_s8_eq500_min100_*_daily.csv"
$outLog = Join-Path $dir "F_flip05_sl10_stars_living_son_s8_eq500_min100_DAILY_WATCH.txt"

Write-Host "=== living Sep/Oct/Nov daily equity watch ===" -ForegroundColor Cyan
Write-Host "Writing also to $outLog"
"" | Set-Content -Path $outLog -Encoding UTF8
$seen = @{}
function Emit([string]$msg) {
    Write-Host $msg
    Add-Content -Path $outLog -Value $msg -Encoding UTF8
}
Emit "---- waiting for daily csv ----"
while ($true) {
    Get-ChildItem $dir -Filter $pat | ForEach-Object {
        $p = $_.FullName
        $rows = Get-Content $p
        if ($rows.Count -lt 2) { return }
        $last = $rows[-1]
        if ($seen[$p] -eq $last) { return }
        $seen[$p] = $last
        $tag = $_.BaseName -replace "F_flip05_sl10_stars_living_son_s8_eq500_min100_", "" -replace "_daily", ""
        $parts = $last -split ","
        if ($parts.Count -ge 3) {
            Emit ("[{0}] {1} mtm={2} pnl={3}" -f $tag, $parts[0], $parts[1], $parts[2])
        } else {
            Emit ("[{0}] {1}" -f $tag, $last)
        }
    }
    Start-Sleep -Seconds 2
}
