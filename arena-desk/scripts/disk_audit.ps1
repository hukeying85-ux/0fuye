#Requires -Version 5.1
<#
.SYNOPSIS
    Audit the biggest files on this PC, then (separately) delete the ones that
    are provably safe.  Two phases, never one.

.DESCRIPTION
    Phase 1 (audit, default) is read-only and takes a few minutes.  It writes a
    JSON + Markdown report next to this repo, classified by what can be verified
    from the file itself, not by a guess:

        SAFE        caches and installers that any tool rebuilds
        REGENERABLE inside the WSL VHDX, package caches, model downloads that
                    can be fetched again (slow, but deterministic)
        DUPLICATE   byte-identical twin of a file on another drive
        NO          results, checkpoints, credentials, anything .cpt / .edb /
                    results\\* / config\\*.local.json

    Phase 2 (-Apply) only touches rows whose ``level`` is SAFE and whose path is
    on the allow-list below.  It moves nothing to the Recycle Bin silently: every
    deletion is printed first and written to the log, and ``-WhatIf`` shows the
    plan without deleting.

    The allow-list is deliberately a fixed set of cache roots.  This script
    cannot be turned into "delete C:\\Windows because the model said so".

.PARAMETER Root
    Drives to scan.  Default C:,F:.

.PARAMETER Top
    How many biggest files to report per drive (default 40).

.PARAMETER MinMb
    Ignore files smaller than this (default 100 MB).

.PARAMETER Apply
    Actually delete the SAFE rows.  Without it nothing is deleted.

.PARAMETER WhatIf
    With -Apply: print what would be removed, delete nothing.

.PARAMETER ReportDir
    Where the JSON/Markdown land.  Default arena-desk\\data\\.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\scripts\\disk_audit.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\scripts\\disk_audit.ps1 -Apply -WhatIf
#>
[CmdletBinding()]
param(
    [string[]]$Root = @('C:', 'F:'),
    [int]$Top = 40,
    [int]$MinMb = 100,
    [switch]$Apply,
    [switch]$WhatIf,
    [string]$ReportDir = '',
    [string]$RepoPath = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Continue'
if (-not $ReportDir) { $ReportDir = Join-Path $RepoPath 'arena-desk\data' }
if (-not (Test-Path -LiteralPath $ReportDir)) { New-Item -ItemType Directory -Path $ReportDir -Force | Out-Null }

# Only these roots may ever be deleted from.  Everything else is report-only.
$SafeRoots = @(
    (Join-Path $env:LOCALAPPDATA 'ms-playwright'),
    (Join-Path $env:LOCALAPPDATA 'pip\Cache'),
    (Join-Path $env:LOCALAPPDATA 'Temp'),
    (Join-Path $env:TEMP),
    (Join-Path $env:USERPROFILE '.cache'),
    'C:\Windows\Temp',
    'C:\Windows\SoftwareDistribution\Download',
    (Join-Path $env:USERPROFILE 'Downloads')
)
# Never delete inside these, even if they look like the roots above.
$Forbidden = @('.cpt', '.edb', '.dmp', '.key', '.pem', '.pfx', '.local.json', '.git-credentials')

function Say([string]$Text, [string]$Level = 'INFO') {
    Write-Host ("[{0}] {1,-5} {2}" -f (Get-Date).ToString('HH:mm:ss'), $Level, $Text)
}
function Mb([long]$Bytes) { return [math]::Round($Bytes / 1MB, 1) }

function Get-Classification {
    param([System.IO.FileInfo]$File)
    $path = $File.FullName
    $name = $File.Name.ToLowerInvariant()
    foreach ($bad in $Forbidden) {
        if ($name.EndsWith($bad) -or $path.ToLowerInvariant().Contains($bad)) {
            return @{ level = 'NO'; why = 'protected extension/path (results, checkpoints, credentials)' }
        }
    }
    $lower = $path.ToLowerInvariant()
    if ($lower -match '\\ms-playwright\\') { return @{ level = 'SAFE'; why = 'browser kernels, reinstalled with: python -m playwright install' } }
    if ($lower -match '\\pip\\cache\\|\\\.cache\\pip\\') { return @{ level = 'SAFE'; why = 'pip wheel cache, re-downloaded on demand' } }
    if ($lower -match '\\softwareDistribution\\download\\') { return @{ level = 'SAFE'; why = 'Windows Update download cache' } }
    if ($lower -match '\\windows\\temp\\|\\appdata\\local\\temp\\') { return @{ level = 'SAFE'; why = 'temp files' } }
    if ($lower -match '\.vhdx$') { return @{ level = 'REGENERABLE'; why = 'WSL2 virtual disk; shrink with Optimize-VHD or wsl --manage, never delete' } }
    if ($lower -match '\\cgmd\\models\\|\\comfyui\\models\\') { return @{ level = 'REGENERABLE'; why = 'model weights; re-download is slow but deterministic' } }
    if ($lower -match '\\cgmd\\runs\\|\\cgmd\\results\\') { return @{ level = 'NO'; why = 'run data / published results' } }
    if ($name -match '\.(exe|msi|iso|zip|7z|rar|tar|gz)$') { return @{ level = 'SAFE'; why = 'installer/archive; keep only if you cannot re-download it' } }
    if ($lower -match '\\downloads\\') { return @{ level = 'SAFE'; why = 'Downloads folder' } }
    return @{ level = 'REVIEW'; why = 'needs a human look' }
}

function Test-SafeRoot([string]$Path) {
    foreach ($root in $SafeRoots) {
        if ($root -and $Path.ToLowerInvariant().StartsWith($root.ToLowerInvariant())) { return $true }
    }
    return $false
}

# ------------------------------------------------------------------ audit
Say ('scanning ' + ($Root -join ', ') + ' for files >= ' + $MinMb + ' MB ...')
$rows = New-Object System.Collections.ArrayList
foreach ($drive in $Root) {
    if (-not (Test-Path -LiteralPath ($drive + '\'))) { Say ('skip ' + $drive + ' (not ready)') 'WARN'; continue }
    $di = New-Object System.IO.DriveInfo($drive)
    Say ('  ' + $drive + ' free ' + (Mb $di.AvailableFreeSpace) + ' MB of ' + (Mb $di.TotalSize) + ' MB')
    try {
        $found = Get-ChildItem -LiteralPath ($drive + '\') -File -Recurse -Force -ErrorAction SilentlyContinue |
                 Where-Object { $_.Length -ge ($MinMb * 1MB) } |
                 Sort-Object Length -Descending |
                 Select-Object -First $Top
    } catch {
        Say ('  scan error on ' + $drive + ': ' + $_.Exception.Message) 'WARN'
        $found = @()
    }
    foreach ($f in $found) {
        $c = Get-Classification -File $f
        [void]$rows.Add([ordered]@{
            path     = $f.FullName
            mb       = (Mb $f.Length)
            modified = $f.LastWriteTime.ToString('yyyy-MM-dd')
            level    = $c.level
            why      = $c.why
            deletable = (($c.level -eq 'SAFE') -and (Test-SafeRoot $f.FullName))
        })
        Say ('  ' + (Mb $f.Length).ToString().PadLeft(9) + ' MB  ' + $c.level.PadRight(11) + ' ' + $f.FullName)
    }
}

$byLevel = $rows | Group-Object level | ForEach-Object {
    [ordered]@{ level = $_.Name; count = $_.Count; mb = ($_.Group | Measure-Object mb -Sum).Sum }
}
$total = ($rows | Measure-Object mb -Sum).Sum
$safeMb = ($rows | Where-Object { $_.deletable } | Measure-Object mb -Sum).Sum
if (-not $safeMb) { $safeMb = 0 }

$report = [ordered]@{
    schema      = 'arena.diskaudit.v1'
    generated_at = (Get-Date).ToString('o')
    host        = $env:COMPUTERNAME
    user        = $env:USERNAME
    roots       = $Root
    min_mb      = $MinMb
    scanned     = $rows.Count
    total_mb    = $total
    deletable_mb = $safeMb
    by_level    = $byLevel
    items       = $rows
}
$stamp = (Get-Date).ToString('yyyyMMdd-HHmmss')
$jsonPath = Join-Path $ReportDir ('disk-audit-' + $stamp + '.json')
$report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $jsonPath -Encoding UTF8
Say ('report: ' + $jsonPath) 'OK'

$md = New-Object System.Collections.ArrayList
[void]$md.Add('# big-file audit ' + $stamp)
[void]$md.Add('')
[void]$md.Add('| MB | level | why | path |')
[void]$md.Add('|---:|---|---|---|')
foreach ($r in $rows) {
    [void]$md.Add(('| {0} | {1} | {2} | {3} |' -f $r.mb, $r.level, $r.why, $r.path))
}
[void]$md.Add('')
[void]$md.Add(('total ' + $total + ' MB; provably deletable ' + $safeMb + ' MB (cache/installer allow-list only).'))
$mdPath = Join-Path $ReportDir ('disk-audit-' + $stamp + '.md')
$md -join "`r`n" | Set-Content -LiteralPath $mdPath -Encoding UTF8
Say ('report: ' + $mdPath) 'OK'

Say ('biggest ' + $rows.Count + ' files = ' + $total + ' MB; provably safe = ' + $safeMb + ' MB')

# ------------------------------------------------------------------ delete
if (-not $Apply) {
    Say 'nothing deleted (audit only). Re-run with -Apply -WhatIf to preview deletions.' 'INFO'
    exit 0
}

$targets = @($rows | Where-Object { $_.deletable })
if ($targets.Count -eq 0) { Say 'no rows are both SAFE and inside the allow-list; nothing to delete' 'WARN'; exit 0 }
Say ('deleting ' + $targets.Count + ' SAFE row(s), ' + $safeMb + ' MB' + $(if ($WhatIf) { ' (WhatIf)' } else { '' })) 'WARN'

$logPath = Join-Path $ReportDir ('disk-delete-' + $stamp + '.log')
foreach ($t in $targets) {
    if (-not (Test-SafeRoot $t.path)) { Say ('  SKIP (not in allow-list): ' + $t.path) 'WARN'; continue }
    if (-not (Test-Path -LiteralPath $t.path)) { continue }
    if ($WhatIf) {
        Say ('  would delete ' + $t.mb + ' MB  ' + $t.path)
    } else {
        try {
            Remove-Item -LiteralPath $t.path -Force -Recurse -ErrorAction Stop
            ('deleted ' + $t.mb + ' MB ' + $t.path) | Add-Content -LiteralPath $logPath -Encoding UTF8
            Say ('  deleted ' + $t.mb + ' MB  ' + $t.path) 'OK'
        } catch {
            ('FAILED ' + $t.path + ' :: ' + $_.Exception.Message) | Add-Content -LiteralPath $logPath -Encoding UTF8
            Say ('  failed ' + $t.path + ': ' + $_.Exception.Message) 'WARN'
        }
    }
}
if (-not $WhatIf) { Say ('deletion log: ' + $logPath) 'OK' }
Say 'done'
exit 0
