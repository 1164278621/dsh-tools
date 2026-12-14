<#
.SYNOPSIS
  downloads-unify.ps1 -- point every downloader at one folder, with a dry run by default.

.DESCRIPTION
  On 2026-12-10 the same thing was done by hand in 6 rounds and still missed one
  client ("对啊为什么你没挪走"). This does the whole set at once:
    1. IDM            HKCU\Software\DownloadManager  DefaultDir
    2. qBittorrent    %APPDATA%\qBittorrent\qBittorrent.ini  DefaultSavePath
    3. BitComet       %APPDATA%\BitComet\BitComet.xml (only if present)
    4. report-only: Windows known folder "Downloads", Edge/Chrome download dir
       (browsers rewrite these on exit; changing them needs the app closed)

  Default is DRY RUN. Nothing is written unless -Apply is given; every write keeps a
  .bak-<stamp> next to the original.

.PARAMETER Dir    Target folder (created if missing).
.PARAMETER Apply  Actually write changes.
.PARAMETER Json   Machine-readable output.

.EXAMPLE
  tools\sys\downloads-unify.cmd                 # show what would change
  tools\sys\downloads-unify.cmd -Dir 'F:\下载' -Apply
#>
[CmdletBinding()]
param(
    [string]$Dir = 'F:\下载',
    [switch]$Apply,
    [switch]$Json
)

$ErrorActionPreference = 'SilentlyContinue'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$rows = New-Object System.Collections.Generic.List[object]
function Row($client, $where, $current, $planned, $action) {
    $rows.Add([pscustomobject]@{ 客户端 = $client; 位置 = $where; 现在 = $current; 改为 = $planned; 动作 = $action })
}

if (-not (Test-Path -LiteralPath $Dir)) {
    if ($Apply) { New-Item -ItemType Directory -Force -Path $Dir | Out-Null }
    else { Write-Host "[dry] target folder does not exist yet: $Dir" -ForegroundColor Yellow }
}

# 1. IDM
$idmKey = 'HKCU:\Software\DownloadManager'
if (Test-Path $idmKey) {
    $cur = (Get-ItemProperty -Path $idmKey -Name DefaultDir).DefaultDir
    if ($cur -ne $Dir) {
        if ($Apply) {
            $bk = Join-Path $env:TEMP "idm-defaultdir-$stamp.reg"
            & reg export 'HKCU\Software\DownloadManager' $bk /y *> $null
            Set-ItemProperty -Path $idmKey -Name DefaultDir -Value $Dir
            Row 'IDM' 'HKCU\...\DownloadManager\DefaultDir' $cur $Dir "已改（备份 $bk）"
        } else {
            Row 'IDM' 'HKCU\...\DownloadManager\DefaultDir' $cur $Dir '将改'
        }
    } else { Row 'IDM' 'HKCU\...\DownloadManager\DefaultDir' $cur $Dir '已一致' }
} else { Row 'IDM' '注册表' '未安装' $Dir '跳过' }

# 2. qBittorrent
$qbIni = Join-Path $env:APPDATA 'qBittorrent\qBittorrent.ini'
if (Test-Path -LiteralPath $qbIni) {
    $text = Get-Content -LiteralPath $qbIni -Raw
    $m = [regex]::Match($text, '(?m)^DefaultSavePath=(.*)$')
    $cur = if ($m.Success) { $m.Groups[1].Value.Trim() } else { '(无此项)' }
    if ($cur -ne $Dir) {
        if ($Apply) {
            $bk = "$qbIni.bak-$stamp"
            Copy-Item -LiteralPath $qbIni -Destination $bk -Force
            if ($m.Success) { $new = $text -replace '(?m)^DefaultSavePath=.*$', "DefaultSavePath=$Dir" }
            else { $new = $text -replace '(?m)^(\[BitTorrent\]\r?\n)', "`$1DefaultSavePath=$Dir`r`n" }
            Set-Content -LiteralPath $qbIni -Value $new -Encoding UTF8 -NoNewline
            Row 'qBittorrent' $qbIni $cur $Dir "已改（备份 $bk）"
        } else { Row 'qBittorrent' $qbIni $cur $Dir '将改' }
    } else { Row 'qBittorrent' $qbIni $cur $Dir '已一致' }
} else { Row 'qBittorrent' $qbIni '未安装' $Dir '跳过' }

# 3. BitComet
$bcXml = Join-Path $env:APPDATA 'BitComet\BitComet.xml'
if (Test-Path -LiteralPath $bcXml) {
    $text = Get-Content -LiteralPath $bcXml -Raw
    $m = [regex]::Match($text, '<DefaultDownloadPath>(.*?)</DefaultDownloadPath>')
    $cur = if ($m.Success) { $m.Groups[1].Value } else { '(无此项)' }
    if ($cur -ne $Dir) {
        if ($Apply) {
            $bk = "$bcXml.bak-$stamp"
            Copy-Item -LiteralPath $bcXml -Destination $bk -Force
            $new = if ($m.Success) { $text -replace '<DefaultDownloadPath>.*?</DefaultDownloadPath>', "<DefaultDownloadPath>$Dir</DefaultDownloadPath>" }
            else { $text }
            Set-Content -LiteralPath $bcXml -Value $new -Encoding UTF8 -NoNewline
            Row 'BitComet' $bcXml $cur $Dir "已改（备份 $bk）"
        } else { Row 'BitComet' $bcXml $cur $Dir '将改' }
    } else { Row 'BitComet' $bcXml $cur $Dir '已一致' }
} else { Row 'BitComet' $bcXml '未安装' $Dir '跳过' }

# 4. 只报告
$known = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -Name '{374DE290-123F-4565-9164-39C4925E467B}').'{374DE290-123F-4565-9164-39C4925E467B}'
Row 'Windows 下载文件夹' 'User Shell Folders\{374DE290-...}' $known $Dir '只报告（改要 SHSetKnownFolderPath）'
Row 'Edge / Chrome' 'Preferences → download.default_directory' '见浏览器设置' $Dir '只报告（浏览器开着会被覆盖，需先退出）'

if ($Json) {
    $rows | ConvertTo-Json -Depth 3
} else {
    $rows | Format-Table -AutoSize -Wrap
    if (-not $Apply) { Write-Host "`n[dry run] 加 -Apply 才会真的改" -ForegroundColor Yellow }
}
