<#
.SYNOPSIS
  disk-audit.ps1 -- one scan that answers "what is eating this drive".

.DESCRIPTION
  The 2026-12-10 cleanup session spent 15+ tool calls walking C->D->E->F one drive at
  a time and still missed things ("你光搬了不引导啊"). This does the whole survey in
  one pass and prints it in the order you actually decide with:

    1. free space per drive
    2. biggest first-level folders (where the bulk is)
    3. biggest files (what to move/delete)
    4. installers and archives > 200 MB (usually safe to delete after install)
    5. empty folders (noise)

  Read-only. It never deletes anything.

.PARAMETER Drives  Drive letters to scan, e.g. C,D,E,F.
.PARAMETER Top     How many rows per section.
.PARAMETER Depth   Directory depth to walk (default 3; deeper = slower).
.PARAMETER Out     Also write a markdown report to this path.

.EXAMPLE
  tools\sys\disk-audit.cmd -Drives C,D,E,F -Top 20
  tools\sys\disk-audit.cmd -Drives D -Depth 2 -Out D:\审计.md
#>
[CmdletBinding()]
param(
    [string[]]$Drives = @('C', 'D', 'E', 'F'),
    [int]$Top = 20,
    [int]$Depth = 3,
    [string]$Out = ''
)

$ErrorActionPreference = 'SilentlyContinue'
$fmt = { param($n) if ($n -ge 1GB) { '{0:N1} GB' -f ($n / 1GB) } elseif ($n -ge 1MB) { '{0:N0} MB' -f ($n / 1MB) } else { '{0:N0} KB' -f ($n / 1KB) } }
$lines = New-Object System.Collections.Generic.List[string]
function Emit($s) { Write-Host $s; $lines.Add($s) }

Emit "# 磁盘审计 $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
Emit ""

foreach ($d in $Drives) {
    $root = "${d}:\"
    if (-not (Test-Path -LiteralPath $root)) { continue }
    $ps = Get-PSDrive -Name $d -ErrorAction SilentlyContinue
    if (-not $ps) { continue }
    # Get-PSDrive 在沙箱里可能给 0；DriveInfo 更稳
    $free = 0; $total = 0
    try {
        $di = New-Object System.IO.DriveInfo("${d}:")
        $free = $di.AvailableFreeSpace
        $total = $di.TotalSize
    } catch {
        $free = [long]$ps.Free
        $total = [long]$ps.Used + $free
    }
    Emit "## $root  可用 $(& $fmt $free) / 共 $(& $fmt $total)"
    Emit ""

    $sw = [Diagnostics.Stopwatch]::StartNew()
    $files = Get-ChildItem -LiteralPath $root -Recurse -File -Force -Depth $Depth -ErrorAction SilentlyContinue |
        Where-Object { $_.Length -gt 0 }
    $sw.Stop()

    # 一级目录占比
    $byDir = $files | Group-Object { ($_.FullName.Substring($root.Length).Split('\')[0]) } |
        ForEach-Object { [pscustomobject]@{ 目录 = $_.Name; 大小 = ($_.Group | Measure-Object Length -Sum).Sum; 文件数 = $_.Count } } |
        Sort-Object 大小 -Descending | Select-Object -First $Top
    Emit "### 一级目录（深度 $Depth）"
    foreach ($r in $byDir) { Emit ("- {0,-28} {1,12}  {2} 个文件" -f $r.目录, (& $fmt $r.大小), $r.文件数) }
    Emit ""

    # 大文件
    Emit "### 最大的 $Top 个文件"
    foreach ($f in ($files | Sort-Object Length -Descending | Select-Object -First $Top)) {
        Emit ("- {0,12}  {1}" -f (& $fmt $f.Length), $f.FullName.Replace($root, ''))
    }
    Emit ""

    # 安装包
    $inst = $files | Where-Object { $_.Extension -in '.exe', '.msi', '.zip', '.7z', '.iso', '.rar' -and $_.Length -gt 200MB } |
        Sort-Object Length -Descending
    if ($inst) {
        $sum = ($inst | Measure-Object Length -Sum).Sum
        Emit "### 安装包/压缩包 >200MB（合计 $(& $fmt $sum)，装完可删）"
        foreach ($f in $inst) { Emit ("- {0,12}  {1}" -f (& $fmt $f.Length), $f.FullName.Replace($root, '')) }
        Emit ""
    }

    # 空目录
    $empty = Get-ChildItem -LiteralPath $root -Recurse -Directory -Force -Depth 2 -ErrorAction SilentlyContinue |
        Where-Object { -not (Get-ChildItem -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue | Select-Object -First 1) }
    if ($empty) {
        Emit "### 空目录（$($empty.Count) 个，前 $Top）"
        foreach ($e in ($empty | Select-Object -First $Top)) { Emit "- $($e.FullName.Replace($root,''))" }
        Emit ""
    }

    Emit "（扫描耗时 $([math]::Round($sw.Elapsed.TotalSeconds,1)) 秒，深度 $Depth）"
    Emit ""
}

if ($Out) {
    $dir = Split-Path -Parent $Out
    if ($dir) { New-Item -ItemType Directory -Force $dir | Out-Null }
    Set-Content -LiteralPath $Out -Value ($lines -join "`r`n") -Encoding UTF8
    Write-Host "报告已写入 $Out" -ForegroundColor Green
}
