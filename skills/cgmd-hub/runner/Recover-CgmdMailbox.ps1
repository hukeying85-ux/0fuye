#Requires -Version 5.1
<#
.SYNOPSIS
    Bootstrap the existing deskfix from a local CMD or Tailscale SSH shell.

.DESCRIPTION
    Fetches the latest worker from the target branch into a temporary directory,
    then runs only the already queued deskfix.  It never queues a new request,
    scans peer repositories, force-pushes a branch, or edits the caller's Git
    index.  The existing deskfix itself is allowed to switch branches as requested.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\Recover-CgmdMailbox.ps1
#>
[CmdletBinding()]
param(
    [string]$RepoPath = '',
    [string]$TargetBranch = 'arena/90e5f729-0fuye',
    [string]$TargetJob = '20261214T113555-g000',
    [string]$MailboxRef = 'hub/mailbox',
    [int]$MaxCycles = 60,
    [int]$DelaySeconds = 5
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:TempDir = ''

function Say([string]$Text) {
    Write-Host ('[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text)
}

function Format-ProcessArg {
    param([string]$Value)
    if ($null -eq $Value -or $Value -eq '') { return '""' }
    if ($Value -notmatch '[\s"]') { return $Value }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return ('"' + $escaped + '"')
}

function Invoke-RepoGit {
    param([string[]]$GitArgs, [int]$TimeoutSeconds = 120)
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = 'git'
    $allArgs = @('-C', $RepoPath) + @($GitArgs)
    $info.Arguments = (@($allArgs | ForEach-Object { Format-ProcessArg -Value ([string]$_) }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $info.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $info
    try {
        $null = $proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit($TimeoutSeconds * 1000)) {
            try { & taskkill.exe /F /T /PID $proc.Id 2>&1 | Out-Null } catch { }
            if (-not $proc.WaitForExit(5000)) { try { $proc.Kill() } catch { } }
            return [pscustomobject]@{ Code = 124; Output = ''; Error = ('git timed out after {0} s' -f $TimeoutSeconds) }
        }
        $outDone = $outTask.Wait(5000)
        $errDone = $errTask.Wait(5000)
        if (-not $outDone -or -not $errDone) {
            return [pscustomobject]@{ Code = 124; Output = ''; Error = 'git output pipe did not close' }
        }
        return [pscustomobject]@{ Code = $proc.ExitCode; Output = $outTask.Result; Error = $errTask.Result.Trim() }
    } catch {
        return [pscustomobject]@{ Code = 127; Output = ''; Error = $_.Exception.Message }
    } finally {
        try { $proc.Dispose() } catch { }
    }
}

function Fetch-Ref([string]$Ref) {
    $spec = '+refs/heads/{0}:refs/remotes/origin/{0}' -f $Ref
    return (Invoke-RepoGit -GitArgs @('fetch', '--quiet', '--no-tags', 'origin', $spec))
}

function Get-Receipt {
    $path = 'origin/{0}:outbox/{1}.json' -f $MailboxRef, $TargetJob
    $raw = Invoke-RepoGit -GitArgs @('show', $path)
    if ($raw.Code -ne 0 -or -not $raw.Output) { return $null }
    try { return ($raw.Output | ConvertFrom-Json -ErrorAction Stop) } catch { return $null }
}

function Test-Receipt {
    param($Receipt)
    if ($null -eq $Receipt) { return 1 }
    Say ('receipt: ' + ($Receipt | ConvertTo-Json -Depth 8 -Compress))
    $branch = [string]$Receipt.detail.branch
    $gitBranch = [string]$Receipt.detail.git_branch
    if ($Receipt.schema -eq 'cgmd.mailbox.result.v1' -and $Receipt.id -eq $TargetJob -and
        $Receipt.kind -eq 'deskfix' -and $branch -eq $TargetBranch -and $gitBranch -eq $TargetBranch -and
        $Receipt.status -in @('ok', 'warn')) {
        Say 'deskfix reached the target branch; verify a fresh worker ledger and subsequent receipts separately'
        return 0
    }
    if ($branch -eq $TargetBranch -and -not $gitBranch) {
        Say 'receipt confirms config only, not git HEAD; inspect branch switch failure or a legacy receipt'; return 7
    }
    if ($branch -eq $TargetBranch) { Say 'branch reached, but the receipt reports a failure; inspect it before retrying' }
    else { Say 'receipt exists but does not confirm the target branch; inspect it before retrying' }
    return 7
}

function Test-MailboxCommandLine {
    param([string]$CommandLine)
    if (-not $CommandLine -or $CommandLine -match '(?i)(?:^|\s)-(?:Command|EncodedCommand|Enc|c|e)(?:\s|=|$)') { return $false }
    return $CommandLine -match '(?i)(?:^|\s)-File(?:\s+|=)(?:\x22(?:[^\x22]*[\\/])?Invoke-CgmdMailbox\.ps1\x22|\x27(?:[^\x27]*[\\/])?Invoke-CgmdMailbox\.ps1\x27|(?:[^\x22\x27\s]*[\\/])?Invoke-CgmdMailbox\.ps1(?=\s|$))'
}

function Stop-StaleMailboxProcess {
    param([int]$StaleMinutes = 120)
    $rows = @()
    try {
        $rows = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
            $_.ProcessId -ne $PID -and $_.Name -in @('powershell.exe', 'pwsh.exe') -and
            (Test-MailboxCommandLine -CommandLine $_.CommandLine)
        })
    } catch {
        try {
            $rows = @(Get-WmiObject Win32_Process -ErrorAction Stop | Where-Object {
                $_.ProcessId -ne $PID -and $_.Name -in @('powershell.exe', 'pwsh.exe') -and
                (Test-MailboxCommandLine -CommandLine $_.CommandLine)
            })
        } catch { }
    }
    $marker = $null
    $markerPath = Join-Path $RepoPath 'skills\cgmd-hub\state\mailbox-recovery.json'
    if (Test-Path -LiteralPath $markerPath) {
        try { $marker = [System.IO.File]::ReadAllText($markerPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json } catch { }
    }
    foreach ($row in $rows) {
        $created = $null
        try {
            if ($row.CreationDate -is [datetime]) { $created = $row.CreationDate }
            elseif ($row.CreationDate) { $created = [System.Management.ManagementDateTimeConverter]::ToDateTime([string]$row.CreationDate) }
        } catch { }
        if ($null -eq $created) { try { $created = (Get-Process -Id $row.ProcessId -ErrorAction Stop).StartTime } catch { } }
        if ($null -eq $created -and $marker -and [int]$marker.pid -eq $row.ProcessId -and $marker.started_at) {
            try { $created = [datetimeoffset]::Parse([string]$marker.started_at).LocalDateTime } catch { }
        }
        if ($null -eq $created) { Say ('mailbox pid {0} is running; age unknown, not stopping it' -f $row.ProcessId); continue }
        $age = ((Get-Date) - $created).TotalMinutes
        if ($age -lt $StaleMinutes) { Say ('mailbox pid {0} is running ({1:N1} min); not stopping it' -f $row.ProcessId, $age); continue }
        Say ('stopping stale mailbox pid {0} ({1:N1} min)' -f $row.ProcessId, $age)
        try { & taskkill.exe /F /T /PID $row.ProcessId 2>&1 | Out-Null } catch { }
        Start-Sleep -Seconds 2
        if ($null -ne (Get-Process -Id $row.ProcessId -ErrorAction SilentlyContinue)) {
            try { Stop-Process -Id $row.ProcessId -Force -ErrorAction Stop } catch { }
            if ($null -ne (Get-Process -Id $row.ProcessId -ErrorAction SilentlyContinue)) {
                Say ('could not stop stale mailbox pid {0}' -f $row.ProcessId)
            }
        }
    }
}

if ($TargetBranch -notmatch '^arena/[A-Za-z0-9._/-]+$' -or $TargetJob -notmatch '^[A-Za-z0-9_-]+$' -or
    $MailboxRef -notmatch '^[A-Za-z0-9._/-]+$') {
    Say 'invalid target branch, job ID or mailbox ref'; exit 2
}
if ($MaxCycles -lt 1 -or $MaxCycles -gt 200 -or $DelaySeconds -lt 0 -or $DelaySeconds -gt 120) {
    Say 'MaxCycles must be 1..200 and DelaySeconds 0..120'; exit 2
}
if (-not $RepoPath) {
    $candidates = @('C:\cgmd\0fuye', 'F:\cgmd\0fuye', 'D:\cgmd\0fuye',
                     (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))))
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath (Join-Path $candidate '.git')) { $RepoPath = $candidate; break }
    }
}
if (-not $RepoPath -or -not (Test-Path -LiteralPath (Join-Path $RepoPath '.git'))) {
    Say 'repo not found; pass -RepoPath C:\cgmd\0fuye'; exit 3
}
$origin = Invoke-RepoGit -GitArgs @('remote', 'get-url', 'origin')
if ($origin.Code -ne 0 -or $origin.Output.Trim() -notmatch '(^|[/:])hukeying85-ux/0fuye(\.git)?$') {
    Say 'origin is not the locked hukeying85-ux/0fuye repository; refusing to run'; exit 4
}
$env:GIT_TERMINAL_PROMPT = '0'
$null = Fetch-Ref -Ref $MailboxRef
$receipt = Get-Receipt
if ($null -ne $receipt) { $code = Test-Receipt -Receipt $receipt; exit $code }
$targetFetch = Fetch-Ref -Ref $TargetBranch
if ($targetFetch.Code -ne 0) { Say ('target branch fetch failed: ' + $targetFetch.Error); exit 6 }
$targetPath = 'origin/{0}:inbox/{1}.json' -f $TargetBranch, $TargetJob
$targetRaw = Invoke-RepoGit -GitArgs @('show', $targetPath)
if ($targetRaw.Code -ne 0) { Say ('existing job not found: ' + $targetPath); exit 6 }
try { $request = $targetRaw.Output | ConvertFrom-Json -ErrorAction Stop } catch { Say 'existing job is not JSON'; exit 6 }
if ($request.schema -ne 'cgmd.mailbox.request.v1' -or $request.id -ne $TargetJob -or
    $request.kind -ne 'deskfix' -or $request.args.branch -ne $TargetBranch) {
    Say 'existing job is not the expected deskfix branch switch; refusing to run'; exit 6
}
$workerRaw = Invoke-RepoGit -GitArgs @('show', ('origin/{0}:skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1' -f $TargetBranch))
if ($workerRaw.Code -ne 0 -or $workerRaw.Output -notmatch 'function Invoke-TargetRecoveryJob' -or $workerRaw.Output -notmatch '\$HubRootPath') {
    Say 'target branch does not contain the targeted recovery worker; fetch the latest branch before retrying'; exit 5
}
$script:TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ('cgmd-mailbox-recovery-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $script:TempDir -Force
$worker = Join-Path $script:TempDir 'Invoke-CgmdMailbox.ps1'
[System.IO.File]::WriteAllText($worker, $workerRaw.Output, (New-Object System.Text.UTF8Encoding($false)))
$hubRoot = Join-Path $RepoPath 'skills\cgmd-hub'
Say ('repo={0}; target={1}; existing job={2}; no new job will be queued' -f $RepoPath, $TargetBranch, $TargetJob)
try {
    for ($cycle = 1; $cycle -le $MaxCycles; $cycle++) {
        $mailboxFetch = Fetch-Ref -Ref $MailboxRef
        if ($mailboxFetch.Code -ne 0) { Say ('mailbox fetch failed: ' + $mailboxFetch.Error) }
        $receipt = Get-Receipt
        if ($null -ne $receipt) { $code = Test-Receipt -Receipt $receipt; exit $code }
        Stop-StaleMailboxProcess
        Say ('direct mailbox cycle {0}/{1}' -f $cycle, $MaxCycles)
        & powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $worker `
            -RepoPath $RepoPath -HubRootPath $hubRoot -Ref $MailboxRef -MaxJobs 1 `
            -TargetBranch $TargetBranch -TargetJob $TargetJob
        $code = $LASTEXITCODE
        Say ('direct mailbox exit ' + $code)
        if ($code -ne 0) { Say 'direct worker failed; inspect skills/cgmd-hub/logs/mailbox-*.log on the desktop'; exit 8 }
        if ($cycle -lt $MaxCycles -and $DelaySeconds -gt 0) { Start-Sleep -Seconds $DelaySeconds }
    }
    $null = Fetch-Ref -Ref $MailboxRef
    $receipt = Get-Receipt
    if ($null -ne $receipt) { $code = Test-Receipt -Receipt $receipt; exit $code }
    Say 'no receipt after bounded cycles; no extra job was queued; inspect the desktop mailbox log'; exit 9
} finally {
    if ($script:TempDir -and (Test-Path -LiteralPath $script:TempDir)) {
        Remove-Item -LiteralPath $script:TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
