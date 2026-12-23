# Watch Dec miss daily equity CSVs and print newest rows.
$ErrorActionPreference = "SilentlyContinue"
$dir = "D:\okxuai\runs\bt_flows"
$pat = "F_flip05_sl10_stars_dec_miss_s8_eq500_min100_*_daily.csv"
$outLog = Join-Path $dir "F_flip05_sl10_stars_dec_miss_s8_eq500_min100_DAILY_WATCH.txt"

Write-Host "=== Dec miss daily equity watch ===" -ForegroundColor Cyan
Write-Host "Writing also to $outLog"
Write-Host "Ctrl+C to stop"
"" | Set-Content -Path $outLog -Encoding UTF8

$seen = @{}
function Emit([string]$msg) {
    Write-Host $msg
    Add-Content -Path $outLog -Value $msg -Encoding UTF8
}

# dump current last line of each file once
Get-ChildItem $dir -Filter $pat | Sort-Object Name | ForEach-Object {
    $rows = Get-Content $_.FullName
    if ($rows.Count -ge 2) {
        $last = $rows[-1]
        $tag = $_.BaseName -replace "F_flip05_sl10_stars_dec_miss_s8_eq500_min100_", "" -replace "_dec25_daily", ""
        $seen[$_.FullName] = $last
        # CSV: date,mtm,... — print readable if possible
        $parts = $last -split ","
        if ($parts.Count -ge 3) {
            Emit ("[{0}] {1} mtm={2} pnl={3}" -f $tag, $parts[0], $parts[1], $parts[2])
        } else {
            Emit ("[{0}] {1}" -f $tag, $last)
        }
    }
}

Emit "---- live ----"
while ($true) {
    Get-ChildItem $dir -Filter $pat | ForEach-Object {
        $p = $_.FullName
        $rows = Get-Content $p
        if ($rows.Count -lt 2) { return }
        $last = $rows[-1]
        if ($seen[$p] -eq $last) { return }
        $seen[$p] = $last
        $tag = $_.BaseName -replace "F_flip05_sl10_stars_dec_miss_s8_eq500_min100_", "" -replace "_dec25_daily", ""
        $parts = $last -split ","
        if ($parts.Count -ge 3) {
            Emit ("[{0}] {1} mtm={2} pnl={3}" -f $tag, $parts[0], $parts[1], $parts[2])
        } else {
            Emit ("[{0}] {1}" -f $tag, $last)
        }
    }
    Start-Sleep -Seconds 2
}
