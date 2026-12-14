<#
.SYNOPSIS
  phone.ps1 -- subcommand front-end for the adb/droid workflow.

.DESCRIPTION
  droid.ps1 already knows how to dump / tap / shot / scroll, but every session still
  rebuilt the same scaffolding (TEMP redirect, device serial, screen size, 一屏一截).
  This wraps it into named actions so the caller only says what it wants.

  actions:
    devices   list devices + screen size (safe now: server is started here, not by adb itself)
    shot      screenshot -> 截图\shot-<time>.png (or -Out)
    dump      list on-screen text + coordinates
    tap       tap by text:  phone.ps1 tap "去订票"
    scroll    scroll N screens: phone.ps1 scroll 2
    cleanup   clear /data/local/tmp/droid on the device (sweep leftovers)

.EXAMPLE
  tools\脚本\phone.ps1 shot -Out 工具补强\截图\home.png
  tools\脚本\phone.ps1 tap "去订票"

.NOTES
  本脚本和 droid.ps1 都会先把 adb 服务拉起来，调用方不会再卡在冷启动上。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)][ValidateSet('devices', 'shot', 'dump', 'tap', 'scroll', 'cleanup')][string]$Action,
    [Parameter(Position = 1)][string]$Text = '',
    [string]$Out = '',
    [int]$N = 1,
    [string]$Serial = ''
)

$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$adb = Join-Path $root 'platform-tools\adb.exe'
if (-not (Test-Path $adb)) { $adb = 'adb' }   # fall back to the adb on PATH
$droid = Join-Path $PSScriptRoot 'droid.ps1'
$env:TEMP = Join-Path $root 'tmp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
Start-Process -FilePath $adb -ArgumentList 'start-server' -WindowStyle Hidden -ErrorAction SilentlyContinue | Out-Null

$devArgs = @()
if ($Serial) { $devArgs = @('-s', $Serial) }

switch ($Action) {
    'devices' {
        & $adb @devArgs devices -l
        & $adb @devArgs shell wm size
    }
    'shot' {
        if (-not $Out) {
            # screenshots are evidence: land them in the *current task folder's* 截图,
            # not on the workspace root (memory rule 2026-11-13)
            $dir = Join-Path (Get-Location).Path '截图'
            New-Item -ItemType Directory -Force $dir | Out-Null
            $Out = Join-Path $dir ("shot-" + (Get-Date -Format 'MMdd-HHmmss') + '.png')
        }
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $droid -Shot -ShotPath $Out -Serial $Serial
        if (-not (Test-Path $Out)) { Write-Host "screenshot failed" -ForegroundColor Red; exit 1 }
        Write-Host "saved: $Out" -ForegroundColor Green
    }
    'dump' {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $droid -Dump -Serial $Serial
    }
    'tap' {
        if (-not $Text) { Write-Host "usage: phone.ps1 tap \"text\"" -ForegroundColor Red; exit 2 }
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $droid -Tap $Text -Serial $Serial
    }
    'scroll' {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $droid -Scroll $N -Serial $Serial
    }
    'cleanup' {
        & $adb @devArgs shell "rm -rf /data/local/tmp/droid" 2>&1 | Out-Null
        Write-Host "device temp cleaned: /data/local/tmp/droid" -ForegroundColor Green
    }
}
