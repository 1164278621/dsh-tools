<#
.SYNOPSIS
  set-icons.ps1 -- give a folder a custom icon that survives Explorer restarts.

.DESCRIPTION
  What it does, in the only order that works:
    1. write desktop.ini with [.ShellClassInfo] IconResource=<icon>,<index>
    2. mark desktop.ini hidden+system
    3. mark the FOLDER read-only (Explorer only honours desktop.ini in a read-only folder)
    4. refresh the shell icon cache (ie4uinit -show)

  The 2026-12-10 session lost 6 rounds to exactly this: "禁止运行脚本",
  "pwsh not recognized", "_icons access denied". Those were execution-policy and
  sandbox problems, not icon problems.

.PARAMETER Folder  Folder to decorate.
.PARAMETER Icon    .ico / .exe / .dll that carries the icon. Default: imageres.dll.
.PARAMETER Index   Icon index inside that file. Default 3 (a plain folder icon).
.PARAMETER DryRun  Show what would be written, change nothing.

.EXAMPLE
  tools\sys\set-icons.cmd -Folder 'D:\Game' -Icon 'D:\Game\game.exe'
  tools\sys\set-icons.cmd -Folder 'D:\下载' -Icon 'C:\Windows\System32\imageres.dll' -Index 3
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$Folder,
    [string]$Icon = "$env:SystemRoot\System32\imageres.dll",
    [int]$Index = 3,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $Folder -PathType Container)) {
    Write-Host "folder not found: $Folder" -ForegroundColor Red
    exit 2
}
$dir = (Resolve-Path -LiteralPath $Folder).Path
if (-not (Test-Path -LiteralPath $Icon)) {
    Write-Host "icon source not found: $Icon" -ForegroundColor Red
    exit 2
}

$ini = Join-Path $dir 'desktop.ini'
$content = @(
    '[.ShellClassInfo]'
    "IconResource=$Icon,$Index"
) -join "`r`n"

$report = [ordered]@{
    folder   = $dir
    icon     = $Icon
    index    = $Index
    desktop  = $ini
    dry_run  = [bool]$DryRun
}

if ($DryRun) {
    $report['content'] = $content
    [pscustomobject]$report | Format-List
    exit 0
}

# 1. write desktop.ini (UTF-16 with BOM is what Explorer itself writes; ANSI-free)
Set-Content -LiteralPath $ini -Value $content -Encoding Unicode -Force
# 2. hidden + system so it does not show up in the listing
cmd /c "attrib +h +s `"$ini`"" | Out-Null
# 3. folder itself must be read-only
cmd /c "attrib +r `"$dir`"" | Out-Null
# 4. tell the shell to re-read icons
try { & "$env:SystemRoot\System32\ie4uinit.exe" -show 2>$null } catch { }

$report['verify_ini'] = (Test-Path -LiteralPath $ini)
$report['verify_content'] = (Get-Content -LiteralPath $ini -Raw).Trim()
$report['ok'] = $report['verify_ini']
[pscustomobject]$report | Format-List
if (-not $report['ok']) { exit 1 }
