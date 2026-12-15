"""Static contract checks for the desk mailbox recovery path.

The Windows worker cannot be executed in the Linux sandbox; these checks guard
its process-launch, locking, and fallback-recovery contracts against regression.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "skills/cgmd-hub/runner"
POLL = (RUNNER / "Invoke-CgmdPoll.ps1").read_text(encoding="utf-8")
WATCHDOG = (RUNNER / "Invoke-CgmdWatchdog.ps1").read_text(encoding="utf-8")
MAILBOX = (RUNNER / "Invoke-CgmdMailbox.ps1").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github/workflows/desk-zero-touch.yml").read_text(encoding="utf-8")


def between(source: str, start: str, end: str) -> str:
    return source[source.index(start):source.index(end, source.index(start) + len(start))]


def test_poll_starts_mailbox_without_cmd_and_checks_the_real_exit_code():
    launch = between(POLL, "function Invoke-MailboxProcess", "function Test-MailboxWorkerRunning")
    for token in (
        "System.Diagnostics.ProcessStartInfo",
        "$info.UseShellExecute = $false",
        "$info.RedirectStandardOutput = $true",
        "$info.RedirectStandardError = $true",
        "ReadToEndAsync()",
        "$proc.WaitForExit",
        "$proc.ExitCode",
        "if ($null -eq $rawCode)",
        "Process.ExitCode was empty",
        "CGMD_MAILBOX_EXIT=",
        "return -1",
        "return -2",
        "$proc.Dispose()",
    ):
        assert token in launch, token
    assert "$env:ComSpec" not in launch
    assert "Start-Process" not in launch

    mailbox = between(POLL, "function Invoke-MailboxOnce", "function Read-JsonFile")
    assert "Invoke-MailboxProcess -Worker $worker" in mailbox
    assert "Publish-Diagnostics -Repo $Repo -Branch $Branch -Label 'mailbox-process'" in mailbox


def test_poll_and_watchdog_avoid_duplicate_workers():
    poll_guard = between(POLL, "function Test-MailboxWorkerRunning", "function Invoke-MailboxOnce")
    assert "Get-CimInstance Win32_Process" in poll_guard
    assert "Get-WmiObject Win32_Process" in poll_guard
    mailbox = between(POLL, "function Invoke-MailboxOnce", "function Read-JsonFile")
    assert "if (Test-MailboxWorkerRunning)" in mailbox
    assert mailbox.index("if (Test-MailboxWorkerRunning)") < mailbox.index("Invoke-MailboxProcess -Worker")

    watchdog_guard = between(WATCHDOG, "function Repair-StalledMailbox", "function Inspect-PollHealth")
    assert "Test-MailboxProcessRunning -KnownPid $knownPid" in watchdog_guard
    assert "Start-Process -FilePath $exe" in watchdog_guard
    assert "-RedirectStandardOutput $out" in watchdog_guard
    assert "-RedirectStandardError $err" in watchdog_guard
    assert "Repair-StalledMailbox -Repo $repo -Branch $branch" in WATCHDOG


def test_mailbox_worker_has_an_exclusive_lock_for_the_poll_watchdog_race():
    assert "mailbox-run.lock" in MAILBOX
    assert "[System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')" in MAILBOX
    assert "$native -eq 32 -or $native -eq 33" in MAILBOX
    assert "another mailbox worker holds mailbox-run.lock" in MAILBOX
    assert "if ($null -ne $script:MailboxLock) { try { $script:MailboxLock.Dispose() }" in MAILBOX
    assert "$script:MailboxJobCeiling = $MaxJobSeconds" in MAILBOX
    assert "$script:MaxJobSeconds = $script:MailboxJobCeiling" in MAILBOX
    assert "Out-String -Width 32768" in MAILBOX
    assert "args.spec_path" in MAILBOX
    assert "'drive_stage'" not in MAILBOX
    assert "'wan_video'" not in MAILBOX


def test_deploy_targets_one_verified_desk_and_does_not_enqueue_on_deploy_only():
    assert "DESK_BRANCH: arena/4e1c3d5c-0fuye" in WORKFLOW
    assert "- arena/7de2a812-0fuye" in WORKFLOW
    assert "doctor_branch != published" in WORKFLOW
    assert "git merge-file -p" in WORKFLOW
    assert "only the three runner files" in WORKFLOW
    assert "if: github.event_name == 'workflow_dispatch' && inputs.dispatch" in WORKFLOW
    assert "if: always() && github.event_name == 'workflow_dispatch' && inputs.dispatch" in WORKFLOW
    assert "git push --force" not in WORKFLOW
    assert "git merge --no-edit -X ours" not in WORKFLOW
