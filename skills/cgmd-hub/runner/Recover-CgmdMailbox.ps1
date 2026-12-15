#Requires -Version 5.1
<#
.SYNOPSIS
    Bootstrap a stalled desktop mailbox from a local or Tailscale SSH shell.

.DESCRIPTION
    The normal poll may be Ready while its cmd.exe child returns no exit code.
    This script runs the already-installed mailbox worker directly, without
    cmd.exe, and checks for an existing deskfix receipt.  It never queues a new
    request, force-pushes a branch, edits the Git index, or changes the config
    itself.  The existing deskfix is allowed to switch branches as requested.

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

function Say([string]$Text) {
    Write-Host ('[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text)
}

function Invoke-RepoGit {
    param([string[]]$GitArgs)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & git -C $RepoPath @GitArgs 2>&1 | Out-String -Width 32768
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previous }
    return [pscustomobject]@{ Code = $code; Output = $output.Trim() }
}

function Fetch-Ref([string]$Ref) {
    $spec = '+refs/heads/{0}:refs/remotes/origin/{0}' -f $Ref
    return (Invoke-RepoGit -GitArgs @('fetch', '--quiet', '--no-tags', 'origin', $spec))
}

function Get-Receipt {
    $path = 'origin/{0}:outbox/{1}.json' -f $MailboxRef, $TargetJob
    $exists = Invoke-RepoGit -GitArgs @('cat-file', '-e', $path)
    if ($exists.Code -ne 0) { return $null }
    $raw = Invoke-RepoGit -GitArgs @('show', $path)
    if ($raw.Code -ne 0) { return $null }
    try { return ($raw.Output | ConvertFrom-Json) } catch { return $null }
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
if ($origin.Code -ne 0 -or $origin.Output -notmatch '(^|[/:])hukeying85-ux/0fuye(\.git)?$') {
    Say 'origin is not the locked hukeying85-ux/0fuye repository; refusing to run'; exit 4
}
$worker = Join-Path $RepoPath 'skills\cgmd-hub\runner\Invoke-CgmdMailbox.ps1'
if (-not (Test-Path -LiteralPath $worker)) { Say ('worker missing: ' + $worker); exit 5 }
$targetFetch = Fetch-Ref -Ref $TargetBranch
if ($targetFetch.Code -ne 0) { Say ('target branch fetch failed: ' + $targetFetch.Output); exit 6 }
$targetPath = 'origin/{0}:inbox/{1}.json' -f $TargetBranch, $TargetJob
$targetRaw = Invoke-RepoGit -GitArgs @('show', $targetPath)
if ($targetRaw.Code -ne 0) { Say ('existing job not found: ' + $targetPath); exit 6 }
try { $request = $targetRaw.Output | ConvertFrom-Json } catch { Say 'existing job is not JSON'; exit 6 }
if ($request.schema -ne 'cgmd.mailbox.request.v1' -or $request.id -ne $TargetJob -or
    $request.kind -ne 'deskfix' -or $request.args.branch -ne $TargetBranch) {
    Say 'existing job is not the expected deskfix branch switch; refusing to run'; exit 6
}
$env:GIT_TERMINAL_PROMPT = '0'
Say ('repo={0}; target={1}; existing job={2}; no new job will be queued' -f $RepoPath, $TargetBranch, $TargetJob)
for ($cycle = 1; $cycle -le $MaxCycles; $cycle++) {
    $null = Fetch-Ref -Ref $MailboxRef
    $receipt = Get-Receipt
    if ($null -ne $receipt) {
        Say ('receipt: ' + ($receipt | ConvertTo-Json -Depth 8 -Compress))
        $branch = [string]$receipt.detail.branch
        if ($branch -eq $TargetBranch -and $receipt.status -in @('ok', 'warn')) {
            Say 'deskfix reached the target branch; verify a fresh worker ledger and subsequent receipts separately'
            exit 0
        }
        Say 'receipt exists but does not confirm the target branch; inspect it before retrying'; exit 7
    }
    Say ('direct mailbox cycle {0}/{1}' -f $cycle, $MaxCycles)
    & powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $worker `
        -RepoPath $RepoPath -Ref $MailboxRef -MaxJobs 1
    $code = $LASTEXITCODE
    Say ('direct mailbox exit ' + $code)
    if ($code -ne 0) { Say 'direct worker failed; inspect skills/cgmd-hub/logs/mailbox-*.log on the desktop'; exit 8 }
    if ($cycle -lt $MaxCycles -and $DelaySeconds -gt 0) { Start-Sleep -Seconds $DelaySeconds }
}
$null = Fetch-Ref -Ref $MailboxRef
$receipt = Get-Receipt
if ($null -ne $receipt) {
    Say ('receipt: ' + ($receipt | ConvertTo-Json -Depth 8 -Compress))
    $branch = [string]$receipt.detail.branch
    if ($branch -eq $TargetBranch -and $receipt.status -in @('ok', 'warn')) { exit 0 }
    Say 'receipt exists but does not confirm the target branch; inspect it before retrying'; exit 7
}
Say 'no receipt after bounded cycles; no extra job was queued; inspect the desktop mailbox log'; exit 9
