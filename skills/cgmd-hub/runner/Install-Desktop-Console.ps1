#Requires -Version 5.1
<#
.SYNOPSIS
    Safely update the desktop worker branch and start Arena Console locally.
.DESCRIPTION
    Run this script from a temporary copy, against the existing desktop clone.
    It takes the poller's exclusive lock; refuses tracked worktree edits and a
    target branch with local-only commits; uses checkout plus fast-forward only
    (never reset/clean); backs up the local hub config; and starts Console on
    127.0.0.1 only. It records pending hub/mailbox deskfix IDs; the updated
    worker blocks deskfix locally. This installer never invokes deskfix or
    changes/starts legacy Arena Desk tasks.
#>
[CmdletBinding()]
param(
    [string]$RepoPath = '',
    [string]$Branch = 'arena/ddd00a95-0fuye'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:Repo = ''
$script:Lock = $null
$script:BranchCheckedOut = $false
$script:ConfigPath = ''
$script:BackupPath = ''
$script:StateRoot = ''
$script:ReportPath = ''
$script:ExitCode = 0
$script:Report = [ordered]@{
    schema = 'arena.console.desktop-install.v1'
    status = 'starting'
    host = $env:COMPUTERNAME
    repo = ''
    old_branch = ''
    old_head = ''
    branch = ''
    head = ''
    branch_home = ''
    config_backup = ''
    old_allow_legacy_desk_actions = $null
    allow_legacy_desk_actions = $null
    hub_mailbox_deskfix_gate = 'not-checked'
    legacy_desk_policy = 'deskfix-and-sync-desk-blocked-unless-local-opt-in'
    console = $null
    legacy_desk_tasks_changed = $false
    autostart_created = $false
    reported_at = [DateTime]::UtcNow.ToString('o')
}

function Invoke-GitResult {
    param([string[]]$GitArgs)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & git -C $script:Repo @GitArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    $text = (($output | ForEach-Object { "$_" }) -join [Environment]::NewLine).Trim()
    $text = $text -replace '(?i)(https?://)[^/@\s]+@', '$1[redacted]@'
    return [pscustomobject]@{ Code = $code; Text = $text }
}

function Invoke-GitText {
    param([string[]]$GitArgs)
    $result = Invoke-GitResult -GitArgs $GitArgs
    if ($result.Code -ne 0) {
        throw ('git ' + ($GitArgs -join ' ') + ' failed: ' + $result.Text)
    }
    return $result.Text
}

function Get-FullPathForCompare {
    param([string]$Path)
    $full = [System.IO.Path]::GetFullPath($Path)
    return $full.TrimEnd([char[]]@([System.IO.Path]::DirectorySeparatorChar,
                                    [System.IO.Path]::AltDirectorySeparatorChar))
}

function Get-PendingDeskfix {
    # Inspect the main mailbox for reporting only. The new worker's local policy
    # blocks deskfix in both this inbox and peer repos without touching Arena Desk.
    $tree = Invoke-GitText -GitArgs @('ls-tree', '-r', '--name-only', 'origin/hub/mailbox', 'inbox/')
    $pending = @()
    if (-not $tree) { return $pending }
    foreach ($path in @($tree -split "`r?`n")) {
        if ($path -notmatch '^inbox/([A-Za-z0-9._-]+)\.json$') { continue }
        $jobId = $matches[1]
        $answerRef = 'origin/hub/mailbox:outbox/' + $jobId + '.json'
        $answer = Invoke-GitResult -GitArgs @('cat-file', '-e', $answerRef)
        if ($answer.Code -eq 0) { continue }
        $requestText = Invoke-GitText -GitArgs @('show', ('origin/hub/mailbox:' + $path))
        try { $request = $requestText | ConvertFrom-Json } catch { $request = $null }
        if ($null -ne $request -and [string]$request.kind -ieq 'deskfix') { $pending += $jobId }
    }
    return $pending
}

function Set-LocalBranchConfig {
    param([string]$ConfigPath, [string]$TargetBranch, [string]$BackupPath)
    Copy-Item -LiteralPath $ConfigPath -Destination $BackupPath -Force
    $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $oldBranch = [string]$cfg.branch
    $oldHome = [string]$cfg.branch_home
    $oldLegacyDeskActions = $null
    if ($null -ne $cfg.PSObject.Properties['allow_legacy_desk_actions']) {
        $oldLegacyDeskActions = $cfg.allow_legacy_desk_actions
    }
    $cfg | Add-Member -NotePropertyName branch -NotePropertyValue $TargetBranch -Force
    $cfg | Add-Member -NotePropertyName branch_home -NotePropertyValue $TargetBranch -Force
    $cfg | Add-Member -NotePropertyName allow_legacy_desk_actions -NotePropertyValue $false -Force
    $tmp = $ConfigPath + '.install-' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $json = ($cfg | ConvertTo-Json -Depth 20) + [Environment]::NewLine
        [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
        [System.IO.File]::Replace($tmp, $ConfigPath, $null)
    } finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    }
    return [pscustomobject]@{ OldBranch = $oldBranch; OldHome = $oldHome; OldLegacyDeskActions = $oldLegacyDeskActions }
}

function Start-ConsoleDeploy {
    param([string]$Repo, [string]$TargetBranch)
    $deployScript = Join-Path (Join-Path $Repo 'skills') 'cgmd-hub\runner\Deploy-Console.ps1'
    if (-not (Test-Path -LiteralPath $deployScript -PathType Leaf)) {
        throw 'Deploy-Console.ps1 is missing after branch checkout'
    }
    $stamp = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
    $stdout = Join-Path $script:StateRoot ('install-console-' + $stamp + '.out.log')
    $stderr = Join-Path $script:StateRoot ('install-console-' + $stamp + '.err.log')
    $powershell = Join-Path $PSHOME 'powershell.exe'
    $argLine = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $deployScript +
               '" -Quiet -RepoPath "' + $Repo + '" -Branch "' + $TargetBranch + '"'
    $child = Start-Process -FilePath $powershell -ArgumentList $argLine -WorkingDirectory $Repo `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    if (-not $child.WaitForExit(90000)) {
        try { Stop-Process -Id $child.Id -Force -ErrorAction SilentlyContinue } catch { }
        throw 'Console deployment did not finish within 90 seconds; check the local logs and health URL'
    }
    if ($child.ExitCode -ne 0) {
        $tail = ''
        if (Test-Path -LiteralPath $stderr) {
            $tail = [string]::Join(' | ', @([System.IO.File]::ReadAllLines($stderr) | Select-Object -Last 8))
        }
        throw ('Console deployment failed with exit ' + $child.ExitCode + '. ' + $tail)
    }
    $payload = $null
    if (Test-Path -LiteralPath $stdout) {
        foreach ($line in @([System.IO.File]::ReadAllLines($stdout))) {
            if (-not $line.Trim().StartsWith('{')) { continue }
            try { $payload = $line | ConvertFrom-Json } catch { $payload = $null }
        }
    }
    if ($null -eq $payload -or $payload.status -ne 'ok' -or $payload.bind -ne '127.0.0.1' -or [int]$payload.port -ne 17900) {
        throw 'Console process started without a verified 127.0.0.1:17900 deployment report'
    }
    return $payload
}

try {
    if (-not $RepoPath) {
        $root = & git rev-parse --show-toplevel 2>&1
        if ($LASTEXITCODE -ne 0) { throw 'run inside the desktop repository or pass -RepoPath' }
        $RepoPath = ([string]$root).Trim()
    }
    $script:Repo = (Resolve-Path -LiteralPath $RepoPath).Path
    $script:Report['repo'] = $script:Repo
    $script:Report['branch'] = $Branch

    if ($Branch -ne 'arena/ddd00a95-0fuye') { throw 'this installer is pinned to arena/ddd00a95-0fuye' }
    $remote = Invoke-GitText -GitArgs @('remote', 'get-url', 'origin')
    if ($remote -notmatch '(?i)^(https?://|ssh://)?([^/@]+@)?github\.com[:/]hukeying85-ux/0fuye(\.git)?/?$') {
        throw 'origin does not match the locked repository'
    }

    $script:ConfigPath = Join-Path (Join-Path (Join-Path $script:Repo 'skills') 'cgmd-hub\config') 'cgmd_hub.local.json'
    if (-not (Test-Path -LiteralPath $script:ConfigPath -PathType Leaf)) {
        throw 'desktop local hub config is missing; refusing to guess its settings'
    }
    $configCheck = Get-Content -LiteralPath $script:ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $lockedRepo = [string]$configCheck.locked_repo
    if ($lockedRepo -and $lockedRepo -ne 'hukeying85-ux/0fuye') {
        throw ('local config locked_repo is unexpected: ' + $lockedRepo)
    }
    $configuredRepo = [string]$configCheck.repo_path
    if ($configuredRepo) {
        $actualPath = Get-FullPathForCompare -Path $script:Repo
        $configuredPath = Get-FullPathForCompare -Path $configuredRepo
        if (-not $actualPath.Equals($configuredPath, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw ('local config repo_path is ' + $configuredRepo + ', not ' + $script:Repo)
        }
    }

    $stateRoot = $env:LOCALAPPDATA
    if (-not $stateRoot) { $stateRoot = $env:TEMP }
    if (-not $stateRoot) { throw 'no writable per-user state directory is available' }
    $script:StateRoot = Join-Path $stateRoot 'ArenaConsole'
    $backupRoot = Join-Path $script:StateRoot 'config-backups'
    New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null
    New-Item -ItemType Directory -Path $script:StateRoot -Force | Out-Null
    $script:ReportPath = Join-Path $script:StateRoot 'desktop-install-report.json'
    $script:Report['report_path'] = $script:ReportPath

    $stateDir = Join-Path (Join-Path (Join-Path $script:Repo 'skills') 'cgmd-hub') 'state'
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
    $lockPath = Join-Path $stateDir 'poll.lock'
    $lockPidPath = Join-Path $stateDir 'poll.pid'
    for ($attempt = 0; $attempt -lt 6 -and $null -eq $script:Lock; $attempt++) {
        try { $script:Lock = [System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None') }
        catch { if ($attempt -lt 5) { Start-Sleep -Seconds 1 } }
    }
    if ($null -eq $script:Lock) { throw 'desktop poll is active; no changes were made. Rerun this installer when the poll is idle.' }

    # Match the poller's lock protocol so it sees our live PID and does not
    # mistake this maintenance window for a stale poll. Leave poll.pid in place;
    # the next poll overwrites it after it acquires the released lock.
    [System.IO.File]::SetLastWriteTimeUtc($lockPath, [DateTime]::UtcNow)
    $pidDoc = [ordered]@{
        pid = $PID
        started_at = [DateTime]::UtcNow.ToString('o')
        script = 'Install-Desktop-Console.ps1'
        host = $env:COMPUTERNAME
    }
    [System.IO.File]::WriteAllText($lockPidPath, ($pidDoc | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
    [System.IO.File]::SetLastWriteTimeUtc($lockPath, [DateTime]::UtcNow)

    $dirty = Invoke-GitText -GitArgs @('status', '--porcelain=v1', '--untracked-files=no')
    if ($dirty) {
        throw ('tracked worktree edits exist; refusing to switch branches: ' + ($dirty -replace "`r?`n", '; '))
    }
    $script:Report['old_branch'] = Invoke-GitText -GitArgs @('rev-parse', '--abbrev-ref', 'HEAD')
    $script:Report['old_head'] = Invoke-GitText -GitArgs @('rev-parse', 'HEAD')

    # Fetch only refs; this does not change the checked-out branch or worktree.
    $null = Invoke-GitText -GitArgs @('fetch', '--quiet', '--no-tags', 'origin',
        ('+refs/heads/' + $Branch + ':refs/remotes/origin/' + $Branch),
        '+refs/heads/hub/mailbox:refs/remotes/origin/hub/mailbox')
    $remoteHead = Invoke-GitText -GitArgs @('rev-parse', '--verify', ('origin/' + $Branch + '^{commit}'))
    $script:Report['remote_head'] = $remoteHead
    $pendingDeskfix = @(Get-PendingDeskfix)
    $script:Report['hub_mailbox_deskfix_gate'] = 'clear'
    if ($pendingDeskfix.Count -gt 0) {
        $script:Report['hub_mailbox_deskfix_gate'] = 'pending-will-be-blocked'
        $script:Report['pending_hub_mailbox_deskfix_ids'] = @($pendingDeskfix)
    }

    # A local target branch is changed only when it can be fast-forwarded. Any
    # local-only commit or divergence is preserved and causes a clean abort.
    $branchRef = 'refs/heads/' + $Branch
    $branchCheck = Invoke-GitResult -GitArgs @('show-ref', '--quiet', '--verify', $branchRef)
    $hasLocalBranch = $false
    if ($branchCheck.Code -eq 0) {
        $hasLocalBranch = $true
        $localTip = Invoke-GitText -GitArgs @('rev-parse', '--verify', $branchRef)
        if ($localTip -ne $remoteHead) {
            $ancestor = Invoke-GitResult -GitArgs @('merge-base', '--is-ancestor', $localTip, $remoteHead)
            if ($ancestor.Code -ne 0) {
                throw ('local target branch has commits not on origin; refusing to overwrite it (local ' +
                       $localTip + ', origin ' + $remoteHead + ')')
            }
        }
    } elseif ($branchCheck.Code -ne 1) {
        throw ('could not inspect the local target branch: ' + $branchCheck.Text)
    }

    if ($hasLocalBranch) {
        $checkout = Invoke-GitResult -GitArgs @('checkout', '--quiet', $Branch)
    } else {
        $checkout = Invoke-GitResult -GitArgs @('checkout', '--quiet', '--track', '-b', $Branch, ('origin/' + $Branch))
    }
    if ($checkout.Code -ne 0) {
        throw ('branch checkout was refused; no untracked files were removed: ' + $checkout.Text)
    }
    $script:BranchCheckedOut = $true
    $head = Invoke-GitText -GitArgs @('rev-parse', 'HEAD')
    if ($head -ne $remoteHead) {
        $ff = Invoke-GitResult -GitArgs @('merge', '--ff-only', '--no-edit', ('origin/' + $Branch))
        if ($ff.Code -ne 0) { throw ('safe fast-forward failed; local changes were not reset: ' + $ff.Text) }
        $head = Invoke-GitText -GitArgs @('rev-parse', 'HEAD')
    }
    if ($head -ne $remoteHead) { throw 'desktop checkout did not reach the fetched remote commit' }
    $dirtyAfter = Invoke-GitText -GitArgs @('status', '--porcelain=v1', '--untracked-files=no')
    if ($dirtyAfter) { throw ('tracked changes appeared during checkout: ' + ($dirtyAfter -replace "`r?`n", '; ')) }

    $script:Report['head'] = $head
    $script:Report['status'] = 'worker-updated'
    $script:BackupPath = Join-Path $backupRoot ('cgmd_hub.local.' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.' + [Guid]::NewGuid().ToString('N') + '.json')
    $configResult = Set-LocalBranchConfig -ConfigPath $script:ConfigPath -TargetBranch $Branch -BackupPath $script:BackupPath
    $script:Report['config_backup'] = $script:BackupPath
    $script:Report['old_config_branch'] = $configResult.OldBranch
    $script:Report['old_branch_home'] = $configResult.OldHome
    $script:Report['old_allow_legacy_desk_actions'] = $configResult.OldLegacyDeskActions
    $script:Report['allow_legacy_desk_actions'] = $false
    $script:Report['branch_home'] = $Branch
    $script:Report['status'] = 'console-starting'

    $script:Report['console'] = Start-ConsoleDeploy -Repo $script:Repo -TargetBranch $Branch
    $script:Report['status'] = 'ok'
} catch {
    $script:ExitCode = 8
    $message = [string]$_.Exception.Message
    [Console]::Error.WriteLine($message)
    if ($script:BranchCheckedOut) {
        $script:Report['status'] = 'partial'
        $script:Report['branch'] = $Branch
        if (-not $script:Report['head']) {
            try { $script:Report['head'] = Invoke-GitText -GitArgs @('rev-parse', 'HEAD') } catch { }
        }
    } else {
        $script:Report['status'] = 'failed'
    }
    $script:Report['error'] = $message
} finally {
    if ($null -ne $script:Lock) {
        try { $script:Lock.Dispose() } catch { }
        $script:Lock = $null
    }
}

$script:Report['reported_at'] = [DateTime]::UtcNow.ToString('o')
$json = $script:Report | ConvertTo-Json -Compress -Depth 12
if ($script:ReportPath) {
    try {
        [System.IO.File]::WriteAllText($script:ReportPath, $json + [Environment]::NewLine,
                                      (New-Object System.Text.UTF8Encoding($false)))
    } catch {
        $script:Report['report_write_error'] = [string]$_.Exception.Message
        $json = $script:Report | ConvertTo-Json -Compress -Depth 12
    }
}
Write-Output $json
exit $script:ExitCode
