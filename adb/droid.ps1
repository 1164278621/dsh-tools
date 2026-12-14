param(
    [string]$Tap,
    [switch]$Dump,
    [switch]$Exact,
    [int]$Index = 0,
    [int]$WaitMs = 800,
    [switch]$Shot,
    [string]$ShotPath,
    [int]$Scroll = 0,
    [string]$Serial = ''
)
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$env:TEMP = Join-Path $root 'tmp'
$env:TMP  = $env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
$adb = Join-Path $root 'platform-tools\adb.exe'
if (-not (Test-Path $adb)) { $adb = 'adb' }   # fall back to the adb on PATH
# adb 冷启动时守护进程会继承调用方的 stdout 句柄，命令返回后管道等不到 EOF，调用方挂死。
# 用 Start-Process 拉服务：不接管道、不 -Wait，守护进程拿不到调用方句柄（README「adb 的坑」）。
Start-Process -FilePath $adb -ArgumentList 'start-server' -WindowStyle Hidden -ErrorAction SilentlyContinue | Out-Null
# 多设备同时连着（手机 + 平板无线）时必须 -Serial，否则 adb 报 more than one device
$devArgs = @()
if ($Serial) { $devArgs = @('-s', $Serial) }
$xmlPath = Join-Path $env:TEMP 'ui.xml'
# 手机端中转目录：用 /data/local/tmp（系统临时区），不往 /sdcard 根目录丢文件
$remoteTmp = '/data/local/tmp/droid'

function Get-UiNodes {
    & $adb @devArgs shell "mkdir -p $remoteTmp" *> $null
    & $adb @devArgs shell "uiautomator dump $remoteTmp/ui.xml" *> $null
    & $adb @devArgs pull "$remoteTmp/ui.xml" $xmlPath *> $null
    & $adb @devArgs shell "rm -f $remoteTmp/ui.xml" *> $null
    if (-not (Test-Path $xmlPath)) { return }
    [xml]$doc = Get-Content $xmlPath -Encoding UTF8 -Raw
    foreach ($n in $doc.SelectNodes('//node')) {
        $label = if ($n.text) { $n.text } elseif ($n.'content-desc') { $n.'content-desc' } else { $null }
        if (-not $label) { continue }
        if ($n.bounds -match '^\[(\d+),(\d+)\]\[(\d+),(\d+)\]$') {
            $x1 = [int]$Matches[1]; $y1 = [int]$Matches[2]
            $x2 = [int]$Matches[3]; $y2 = [int]$Matches[4]
            [pscustomobject]@{
                Text      = $label
                X         = [int](($x1 + $x2) / 2)
                Y         = [int](($y1 + $y2) / 2)
                Clickable = $n.clickable
            }
        }
    }
}

if ($Dump -or $Tap) {
    $nodes = @(Get-UiNodes)
}

if ($Dump) {
    $nodes | Sort-Object Y, X | Format-Table -AutoSize | Out-String -Width 120
}

if ($Tap) {
    $hits = @($nodes | Where-Object {
        if ($Exact) { $_.Text -eq $Tap } else { $_.Text -like "*$Tap*" }
    })
    if ($hits.Count -eq 0) {
        Write-Output "NOT FOUND: $Tap"
        exit 2
    }
    $target = $hits[[Math]::Min($Index, $hits.Count - 1)]
    & $adb @devArgs shell input tap $target.X $target.Y *> $null
    Write-Output ("TAPPED: {0} @ {1},{2}  ({3}/{4} matches)" -f $target.Text, $target.X, $target.Y, ($Index + 1), $hits.Count)
    Start-Sleep -Milliseconds $WaitMs
}

if ($Scroll -gt 0) {
    for ($i = 0; $i -lt $Scroll; $i++) {
        & $adb @devArgs shell input swipe 540 1700 540 1000 450 *> $null
        Start-Sleep -Milliseconds 1200
    }
    Write-Output "SCROLLED x$Scroll (700px finger step)"
}

if ($Shot) {
    if (-not $ShotPath) { $ShotPath = Join-Path $env:TEMP 'shot.png' }
    & $adb @devArgs shell "mkdir -p $remoteTmp" *> $null
    & $adb @devArgs shell "screencap -p $remoteTmp/shot.png" *> $null
    # adb 写不了中文路径，先落到 ASCII 中转目录再挪
    $stageShot = Join-Path $env:TEMP 'shot-stage.png'
    & $adb @devArgs pull "$remoteTmp/shot.png" $stageShot *> $null
    & $adb @devArgs shell "rm -f $remoteTmp/shot.png" *> $null
    if (Test-Path -LiteralPath $stageShot) { Move-Item -LiteralPath $stageShot -Destination $ShotPath -Force }
    Write-Output "SHOT: $ShotPath"
}
