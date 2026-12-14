<#
.SYNOPSIS
  script_health.ps1 -- one command: is anything broken in a script tree?

.DESCRIPTION
  Checks, in this order:
    1. Python syntax (delegates to py_syntax.py)
    2. PowerShell parse (all .ps1)
    3. encodings (.ps1 with Chinese must be UTF-8 with BOM; .cmd must be ASCII or GBK)
    4. plaintext API keys (sk-...)
    5. .cmd entry targets (%~dp0xxx that do not exist)

  FAIL means "broken now", WARN means "will bite later". Exit code: 0 = no FAIL, 1 = FAIL.

.PARAMETER Root   Script tree to scan. Default: parent of this script's folder.
.PARAMETER Quiet  Only print FAILs.

.EXAMPLE
  .\script_health.ps1
  .\script_health.ps1 -Root D:\some\dir
#>
[CmdletBinding()]
param(
    [string]$Root = '',
    [switch]$Quiet
)

$ErrorActionPreference = 'Continue'
if (-not $Root) { $Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
$Root = (Resolve-Path $Root).Path

$skipDirs = @('node_modules', '.git', 'pylibs', 'war', 'wcp', 'so', 'fw', 'nlp',
    'pyplot', 'mplcache', 'site-packages', '__pycache__', '.tmp', 'gopeed',
    'platform-tools', 'scrcpy', 'llama-vulkan', 'three-0.187.0', 'tmp', 'venv', '.venv', 'dist', 'build')

$fails = New-Object System.Collections.Generic.List[string]
$warns = New-Object System.Collections.Generic.List[string]

function Say([string]$m, [string]$c = 'Gray') {
    if (-not $Quiet) { Write-Host $m -ForegroundColor $c }
}
function Rel([string]$p) { $p.Substring($Root.Length).TrimStart('\') }
function Fail([string]$m) { $fails.Add($m); Write-Host "  FAIL $m" -ForegroundColor Red }
function Warn([string]$m) { $warns.Add($m); Say "  WARN $m" Yellow }

$all = @(Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
    $rel = $_.FullName.Substring($Root.Length).TrimStart('\')
    $skip = $false
    foreach ($s in $skipDirs) {
        if ($rel -like "*\$s\*" -or $rel -like "$s\*") { $skip = $true; break }
    }
    -not $skip
})
Say ("scan {0} ({1} files)" -f $Root, $all.Count) Cyan

# ---------- 1. Python syntax
Say "`n[1/5] Python syntax" Cyan
$pyOut = & python (Join-Path $PSScriptRoot 'py_syntax.py') $Root 2>&1
$pyLines = @($pyOut | ForEach-Object { "$_" } | Where-Object { $_ -ne '' })
$pyFail = @($pyLines | Where-Object { $_ -like 'FAIL *' })
foreach ($l in $pyFail) { Fail $l }
$pySum = @($pyLines | Where-Object { $_ -like 'py *' }) | Select-Object -Last 1
if ($pySum) { Say "  $pySum" $(if ($pyFail.Count) { 'Red' } else { 'DarkGray' }) }

# ---------- 2. PowerShell parse
Say "`n[2/5] PowerShell parse" Cyan
$ps1 = @($all | Where-Object { $_.Extension -eq '.ps1' })
$bad = 0
foreach ($f in $ps1) {
    $tok = $null; $err = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tok, [ref]$err)
    if ($err.Count -gt 0) {
        $bad++
        Fail ("{0} L{1}: {2}" -f (Rel $f.FullName), $err[0].Extent.StartLineNumber, $err[0].Message)
    }
}
Say ("  ps1 {0}, parse failures {1}" -f $ps1.Count, $bad) $(if ($bad) { 'Red' } else { 'DarkGray' })

# ---------- 3. encodings
Say "`n[3/5] encodings" Cyan
$strict = [System.Text.Encoding]::GetEncoding('utf-8',
    [System.Text.EncoderFallback]::ExceptionFallback,
    [System.Text.DecoderFallback]::ExceptionFallback)
$encIssues = 0
foreach ($f in @($all | Where-Object { $_.Extension -in @('.ps1', '.cmd', '.bat') })) {
    $b = [System.IO.File]::ReadAllBytes($f.FullName)
    if ($b.Length -eq 0) { continue }
    $nonAscii = $false
    foreach ($x in $b) { if ($x -gt 127) { $nonAscii = $true; break } }
    if (-not $nonAscii) { continue }
    $bom = ($b.Length -ge 3 -and $b[0] -eq 0xEF -and $b[1] -eq 0xBB -and $b[2] -eq 0xBF)
    $utf8ok = $true
    try { [void]$strict.GetString($b) } catch { $utf8ok = $false }
    if ($f.Extension -eq '.ps1') {
        if ($utf8ok -and -not $bom) {
            $encIssues++
            Fail ("{0}: Chinese .ps1 without BOM; PowerShell 5.1 reads it as ANSI and can eat quotes" -f (Rel $f.FullName))
        }
    }
    elseif ($utf8ok) {
        $encIssues++
        Warn ("{0}: UTF-8 Chinese inside .cmd; cmd parses bytes with the console code page" -f (Rel $f.FullName))
    }
}
Say ("  encoding issues {0}" -f $encIssues) $(if ($encIssues) { 'Red' } else { 'DarkGray' })

# ---------- 4. secrets
Say "`n[4/5] plaintext keys" Cyan
$hits = 0
foreach ($f in @($all | Where-Object { $_.Extension -in @('.py', '.ps1', '.cmd', '.mjs', '.js', '.json', '.yaml', '.yml', '.txt', '.md') })) {
    if ($f.Length -gt 2MB) { continue }
    if ($f.FullName -eq $PSCommandPath) { continue }
    $t = ''
    try { $t = [System.IO.File]::ReadAllText($f.FullName) } catch { continue }
    foreach ($m in [regex]::Matches($t, '(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{20,}')) {
        $hits++
        Fail ("{0}: plaintext API key ({1}...)" -f (Rel $f.FullName), $m.Value.Substring(0, 8))
    }
}
Say ("  API key hits {0}" -f $hits) $(if ($hits) { 'Red' } else { 'DarkGray' })

# ---------- 5. .cmd entry targets
Say "`n[5/5] .cmd entry targets" Cyan
$cmdBroken = 0
foreach ($f in @($all | Where-Object { $_.Extension -eq '.cmd' })) {
    $t = ''
    try { $t = [System.IO.File]::ReadAllText($f.FullName) } catch { continue }
    foreach ($m in [regex]::Matches($t, '%~dp0([A-Za-z0-9_\-\.]+\.(?:py|ps1|mjs|js|exe))')) {
        $target = Join-Path $f.DirectoryName $m.Groups[1].Value
        if (-not (Test-Path -LiteralPath $target)) {
            $cmdBroken++
            Fail ("{0}: target missing: {1}" -f (Rel $f.FullName), $m.Groups[1].Value)
        }
    }
}
Say ("  .cmd broken entries {0}" -f $cmdBroken) $(if ($cmdBroken) { 'Red' } else { 'DarkGray' })

# ---------- result
Say ""
$color = if ($fails.Count) { 'Red' } elseif ($warns.Count) { 'Yellow' } else { 'Green' }
Say ("== FAIL {0}, WARN {1} ==" -f $fails.Count, $warns.Count) $color
if ($fails.Count -eq 0 -and $warns.Count -eq 0) { Say "  clean" Green }
exit ([int]($fails.Count -gt 0))
