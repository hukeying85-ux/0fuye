"""Contracts for unwedging the desktop mailbox without another queued job."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "skills" / "cgmd-hub" / "runner"
MAILBOX = RUNNER / "Invoke-CgmdMailbox.ps1"
POLL = RUNNER / "Invoke-CgmdPoll.ps1"
WATCHDOG = RUNNER / "Invoke-CgmdWatchdog.ps1"
RECOVERY = RUNNER / "Recover-CgmdMailbox.ps1"


def source(path):
    raw = path.read_bytes()
    return raw.decode("ascii")


def function(text, name, next_name):
    return text[text.index("function " + name):text.index("function " + next_name)]


def matcher(body):
    negative = re.search(r"-match '([^']+)'", body).group(1)
    positive = re.search(r"return \$CommandLine -match '([^']+)'", body).group(1)
    return re.compile(negative), re.compile(positive)


def test_all_scripts_are_ascii_and_share_exact_process_matching():
    patterns = []
    for path in (POLL, WATCHDOG, RECOVERY):
        text = source(path)
        if path == POLL:
            body = function(text, "Test-MailboxCommandLine", "Test-MailboxWorkerRunning")
        elif path == WATCHDOG:
            body = function(text, "Test-MailboxCommandLine", "Get-MailboxProcesses")
        else:
            body = function(text, "Test-MailboxCommandLine", "Stop-StaleMailboxProcess")
        patterns.append(body)
    assert len(set(patterns)) == 1
    negative, positive = matcher(patterns[0])
    positive_cases = [
        'powershell.exe -NoLogo -NoProfile -File "C:\\cgmd\\0fuye\\skills\\cgmd-hub\\runner\\Invoke-CgmdMailbox.ps1" -Quiet',
        'pwsh -File /tmp/cgmd-mailbox-recovery/Invoke-CgmdMailbox.ps1',
        'powershell.exe -File="C:\\Program Files\\Arena Desk\\Invoke-CgmdMailbox.ps1"',
        "powershell.exe -File 'C:\\Program Files\\Arena Desk\\Invoke-CgmdMailbox.ps1'",
        'powershell.exe -File Invoke-CgmdMailbox.ps1',
    ]
    negative_cases = [
        'powershell.exe -File "C:\\cgmd\\Invoke-CgmdPoll.ps1"',
        'powershell.exe -Command "Get-Content Invoke-CgmdMailbox.ps1"',
        'powershell.exe -Command "powershell -File C:\\cgmd\\Invoke-CgmdMailbox.ps1"',
        'powershell.exe -File C:\\cgmd\\NotInvoke-CgmdMailbox.ps1',
        'powershell.exe -File C:\\cgmd\\Invoke-CgmdMailbox.ps1.bak',
        'powershell.exe -File Other.ps1 -Arg C:\\cgmd\\Invoke-CgmdMailbox.ps1',
    ]
    for line in positive_cases:
        assert not negative.search(line) and positive.search(line), line
    for line in negative_cases:
        assert negative.search(line) or not positive.search(line), line


def test_recovery_downloads_latest_worker_and_runs_only_the_existing_job():
    text = source(RECOVERY)
    assert "20261214T113555-g000" in text
    assert "arena/90e5f729-0fuye" in text
    assert "origin/{0}:skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1" in text
    assert "function Invoke-TargetRecoveryJob" in text
    assert "$HubRootPath" in text
    assert "-HubRootPath $hubRoot -Ref $MailboxRef -MaxJobs 1" in text
    assert "-TargetBranch $TargetBranch -TargetJob $TargetJob" in text
    assert "request.schema -ne 'cgmd.mailbox.request.v1'" in text
    assert "request.kind -ne 'deskfix'" in text
    assert "request.args.branch -ne $TargetBranch" in text
    assert "$gitBranch -eq $TargetBranch" in text
    assert "receipt confirms config only, not git HEAD" in text
    assert "no new job will be queued" in text
    assert "push --force" not in text and "reset --hard" not in text


def test_target_mode_never_scans_peers_or_queues_a_selftest():
    text = source(MAILBOX)
    assert "if (-not $targetMode) { $null = Add-SelfTestRequest }" in text
    assert "if (-not $targetMode -and (Test-Path -LiteralPath $inboxDir))" in text
    assert "if (-not $targetMode -and $peerBudget -gt 0)" in text
    assert "targeted recovery refused to create or rebuild the mailbox branch" in text
    assert "Invoke-TargetRecoveryJob -TargetBranch $TargetBranch -TargetJob $TargetJob" in text
    assert "target_receipt = $script:TargetReceipt" in text
    start = text.index("function Invoke-TargetRecoveryJob")
    target = text[start:text.index("# main", start)]
    assert "request.kind -ne 'deskfix'" in target
    assert "request.args.branch -ne $TargetBranch" in target
    assert "Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('show', $path) -TimeoutSeconds 30" in target
    assert "Write-JsonFile -Path $answerPath -Data $answer" in target
    deskfix = text[text.index("function Invoke-JobDeskfix"):text.index("function Invoke-JobShell")]
    assert "if ($checkout.Code -ne 0)" in deskfix
    assert "refusing to reset the current branch" in deskfix
    assert "$branchSwitchOk = ($current.Code -eq 0 -and $actualBranch -eq $branchValue)" in deskfix
    assert "git_branch = $actualBranch" in deskfix
    assert "if ($branchValue -and -not $branchSwitchOk)" in deskfix


def test_peer_fetch_is_bounded_batched_utf8_and_case_safe():
    text = source(MAILBOX)
    assert "$peerRef = [string]$Ref" in text
    assert "Get-PeerRemoteHeads" in text
    assert "peer_ref_cache_seconds" in text
    assert "peer_budget_seconds" in text
    assert "Get-PeerChangedRefs -Url $peer.Url -Refs $refs -Tracking $tracking" in text
    assert "Fetch-PeerRef -Url $peer.Url -WantedRefs $wanted -Tracking $tracking" in text
    assert "--depth', '1'" in text
    assert "--filter=blob:limit=" in text
    assert "http.lowSpeedTime=" in text
    assert "StandardOutputEncoding = [System.Text.Encoding]::UTF8" in text
    assert "StandardErrorEncoding = [System.Text.Encoding]::UTF8" in text
    assert "if ($last.Code -eq 0 -or $last.Code -eq 124) { break }" in text
    assert "Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('show', ($refPath + ':' + $name)) -TimeoutSeconds $blobTimeout" in text
    assert "'fetch', '--quiet', '--no-tags', 'origin'" in text


def test_poll_diagnostics_do_not_abort_on_an_exclusive_log():
    text = source(POLL)
    assert "[System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete" in text
    assert "[System.IO.File]::Open($Path, 'Open', 'Read', $share)" in text
    assert "return @('[log unavailable: ' + $_.Exception.Message + ']')" in text
    assert "if ($queue.Count -gt $Count) { $null = $queue.Dequeue() }" in text
    assert "[System.IO.File]::ReadAllLines" not in text
    assert "'add', '-f', '--', 'results/status/desktop_diagnostics.log'" in text
    assert "Get-LogTailSafe -Path $script:RunOut -Count 1000" in text
    native = text.index("Send-Beacon -Title '[CGMD] gmx smoke result'")
    remove = text.index("Remove-Item -LiteralPath $requestFile -Force -ErrorAction SilentlyContinue", native)
    publish = text.index("Publish-Diagnostics -Repo $repo -Branch $branch -Label 'gmx-smoke-native'", native)
    assert remove < publish


def test_watchdog_reports_real_pids_and_only_kills_a_proven_stale_process():
    text = source(WATCHDOG)
    assert "[int]$ProcessStaleMinutes = 120" in text
    assert "Get-MailboxProcesses -KnownPid $knownPid -KnownStarted $knownStarted" in text
    assert "$_.age_minutes -lt 0 -or $_.age_minutes -lt $ProcessStaleMinutes" in text
    assert "$_.age_minutes -ge $ProcessStaleMinutes" in text
    assert "pid {0} parent {1} age {2:N1} min" in text
    assert "taskkill.exe /F /T /PID $row.pid" in text
    assert "$holderPid -gt 0 -and -not $alive -and $age -ge $OrphanMinutes" in text
