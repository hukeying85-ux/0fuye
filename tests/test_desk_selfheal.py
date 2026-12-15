"""The desk-side half of the self-heal chain, audited without Windows.

There is no PowerShell in CI and no workstation to poke, so what is tested here
is the contract between the three pieces that have to agree for the desk to
repair itself:

* ``Invoke-CgmdWatchdog.ps1`` - the repair brain (poll task, watchdog task,
  sleep settings, panel, stale locks) and the only reader/writer of the two
  channel files;
* ``Invoke-CgmdPoll.ps1`` - must read ``results/status/desk_heal_request.json``
  *before* it calls the mailbox worker, because a wedged worker is one of the
  things this exists to survive;
* ``core/desk_watchdog.py`` + ``.github/workflows/desk-watchdog.yml`` - the
  off-machine half, which writes that file from a repository token.

A schema string that drifts between the Python and the PowerShell side would
mean the request is dropped silently, so the names are asserted on both sides.
"""

from __future__ import annotations

import os
import re

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RUNNER = os.path.join(REPO_ROOT, "skills", "cgmd-hub", "runner")
WATCHDOG = os.path.join(RUNNER, "Invoke-CgmdWatchdog.ps1")
VBS = os.path.join(RUNNER, "CgmdWatchdog.vbs")
REGISTRAR = os.path.join(RUNNER, "Register-CgmdWatchdogTask.ps1")
POLL_REGISTRAR = os.path.join(RUNNER, "Register-CgmdHubTask.ps1")
POLL = os.path.join(RUNNER, "Invoke-CgmdPoll.ps1")
MAILBOX = os.path.join(RUNNER, "Invoke-CgmdMailbox.ps1")
RECOVERY = os.path.join(RUNNER, "Recover-CgmdMailbox.ps1")
BOOTSTRAP = os.path.join(REPO_ROOT, "skills", "cgmd-hub", "bootstrap_desktop.ps1")
WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows", "desk-watchdog.yml")
PYTHON_SIDE = os.path.join(REPO_ROOT, "core", "desk_watchdog.py")

HEAL_REQUEST = "results/status/desk_heal_request.json"
HEAL_ACK = "results/status/desk_heal_ack.json"
SELFHEAL_REPORT = "results/status/desk_selfheal.json"


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


@pytest.fixture(scope="module")
def watchdog_source():
    return _read(WATCHDOG)


@pytest.fixture(scope="module")
def poll_source():
    return _read(POLL)


def test_the_repair_brain_exists_and_is_pure_ascii():
    """Windows PowerShell 5.1 on a GBK code page must parse it (repo-wide rule)."""
    assert os.path.exists(WATCHDOG)
    raw = open(WATCHDOG, "rb").read()
    raw.decode("ascii")                      # raises on the first non-ASCII byte


def test_it_owns_the_two_channel_files_and_the_same_schema_names_as_python():
    source = _read(WATCHDOG)
    python_side = _read(PYTHON_SIDE)
    for token in ("cgmd.desk.heal.v1", "cgmd.desk.healack.v1", "cgmd.desk.selfheal.v1"):
        assert token in source, token
    assert "desk_heal_request.json" in source
    assert "desk_heal_ack.json" in source
    assert SELFHEAL_REPORT.split("/")[-1] in source
    # the off-machine writer and the on-desk reader must agree on the paths
    assert HEAL_REQUEST in python_side
    assert HEAL_ACK in python_side
    assert "cgmd.desk.heal.v1" in python_side
    assert "cgmd.desk.healack.v1" in python_side


def test_it_repairs_everything_that_makes_a_healthy_desk_look_dead(watchdog_source):
    for needle in ("CGMD-Hub-Poll", "CGMD-Hub-Watchdog", "Register-CgmdHubTask.ps1",
                   "Register-CgmdWatchdogTask.ps1", "poll.lock", "poll.pid",
                   "standby-timeout-ac", "hibernate-timeout-ac", "18765",
                   "arena-desk-panel", "launch_panel.ps1"):
        assert needle in watchdog_source, needle


def test_a_sleeping_machine_is_treated_as_a_failure_not_as_normal(watchdog_source):
    """A desktop that sleeps is a desktop that stops answering, and nothing off
    the machine can boot it - so the power plan is repaired, not merely read."""
    assert "powercfg.exe /change" in watchdog_source
    for target in ("standby-timeout-ac", "hibernate-timeout-ac"):
        assert target in watchdog_source, target
    assert "' 0'" in watchdog_source            # ... and set to never, not merely read
    assert "WakeToRun" in _read(REGISTRAR)


def test_every_check_is_recorded_and_failures_are_not_fatal(watchdog_source):
    assert "function Add-Check" in watchdog_source
    assert "$ErrorActionPreference = 'Continue'" in watchdog_source
    # exit codes: 0 healthy, 6 repaired, 7 still broken, 9 crashed
    for code in ("exit $exitCode", "$exitCode = 7", "$exitCode = 6", "exit 9"):
        assert code in watchdog_source


def test_it_never_asks_a_human_for_anything(watchdog_source):
    for forbidden in ("Read-Host", "pause", "Out-GridView", "$Host.UI.PromptForChoice"):
        assert forbidden not in watchdog_source


def test_a_stale_lock_held_by_a_wedged_poll_is_force_released(watchdog_source):
    """poll.pid can vanish while the child still holds poll.lock on Windows."""
    assert "function Stop-StalePollProcesses" in watchdog_source
    assert "Get-CimInstance Win32_Process" in watchdog_source
    assert "Invoke-CgmdPoll\\.ps1" in watchdog_source
    assert "CgmdPoll\\.vbs" in watchdog_source
    assert "Stop-Process -Id $proc.ProcessId -Force" in watchdog_source
    assert "if (Test-Path -LiteralPath $lock)" in watchdog_source
    assert "still held after process cleanup" in watchdog_source


# ---------------------------------------------------------------------------
# the silent entry point and the task that starts it
# ---------------------------------------------------------------------------
def test_the_vbs_entry_point_is_hidden_and_points_at_the_watchdog():
    source = _read(VBS)
    source.encode("ascii")
    assert "Invoke-CgmdWatchdog.ps1" in source
    assert "CGMDHub.exe" in source
    # 0 = hidden window, False = do not wait: the same shape as CgmdPoll.vbs
    assert re.search(r"shell\.Run cmd, 0, False", source)


def test_the_registrar_repeats_forever_and_survives_a_reboot():
    source = _read(REGISTRAR)
    source.encode("ascii")
    assert "$TaskName = 'CGMD-Hub-Watchdog'" in source
    assert "$IntervalSeconds = 300" in source
    assert "-RepetitionInterval" in source
    assert "-RepetitionDuration (New-TimeSpan -Days 3650)" in source
    assert "New-ScheduledTaskTrigger -AtLogOn" in source
    assert "-StartWhenAvailable" in source
    assert "-MultipleInstances Ignore" in source
    assert "$settings.WakeToRun = $true" in source
    # the action must stay windowless: wscript.exe (GUI) or the winexe wrapper
    assert "wscript.exe" in source or "$WscriptPath" in source
    assert "Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers" in source


def test_the_poll_registrar_wakes_and_survives_a_reboot_like_the_watchdog():
    """The poll is the product; the watchdog is only the healer.

    Measured 2026-12-05: the desk went silent for 7+ hours and only the
    watchdog task carried WakeToRun + AtLogOn.  The poll task needs both too,
    or a sleeping/rebooted machine never polls again on its own.
    """
    source = _read(POLL_REGISTRAR)
    source.encode("ascii")
    assert "$TaskName = 'CGMD-Hub-Poll'" in source
    assert "-RepetitionInterval" in source
    assert "New-ScheduledTaskTrigger -AtLogOn" in source
    assert "$settings.WakeToRun = $true" in source
    assert "Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers" in source


# ---------------------------------------------------------------------------
# the poll loop has to honour a heal request before the mailbox worker
# ---------------------------------------------------------------------------
def test_the_poll_loop_answers_a_heal_request(poll_source):
    assert "function Invoke-SelfHeal" in poll_source
    assert HEAL_REQUEST.split("/")[-1] in poll_source
    assert "Invoke-CgmdWatchdog.ps1" in poll_source
    assert "-HealRequestPath" in poll_source and "-AckPath" in poll_source


def test_the_self_heal_step_runs_before_the_mailbox_worker(poll_source):
    """Ordering is the whole point: a wedged worker must not hide a repair."""
    heal_at = poll_source.index("Invoke-SelfHeal -Repo")
    mailbox_at = poll_source.index("Invoke-MailboxOnce -Repo")
    assert heal_at < mailbox_at


def test_the_poll_loop_throttles_its_own_watchdog_calls(poll_source):
    """-FromPoll every cycle would double the work; every N minutes is enough."""
    assert "watchdog_interval_minutes" in poll_source
    assert "-FromPoll" in poll_source


def test_poll_capture_uses_per_call_cmd_and_never_reuses_a_stale_exit(poll_source):
    assert "[System.IO.Path]::ChangeExtension($OutFile, '.cmd')" in poll_source
    assert "WriteAllText($OutFile, ''," in poll_source
    assert "captured command returned no exit marker" in poll_source
    assert "return -2" in poll_source


def test_mailbox_bypasses_cmd_and_records_an_actual_child_exit(poll_source):
    body = poll_source[poll_source.index("function Invoke-MailboxProcess"):poll_source.index("function Invoke-MailboxOnce")]
    for token in ("System.Diagnostics.ProcessStartInfo", "$info.UseShellExecute = $false",
                  "$info.CreateNoWindow = $true", "$info.RedirectStandardOutput = $true",
                  "$info.RedirectStandardError = $true", "ReadToEndAsync()", "$proc.WaitForExit",
                  "$proc.ExitCode", "CGMD_MAILBOX_EXIT", "return -1", "return -2", "$proc.Dispose()",
                  "if ($null -eq $rawCode)", "Process.ExitCode was empty"):
        assert token in body, token
    assert "-NonInteractive" in body
    assert "-Quiet" in body
    assert "Start-Process" not in body
    assert "$env:ComSpec" not in body
    assert "Invoke-MailboxProcess -Worker $worker" in poll_source


def test_mailbox_failures_publish_the_child_and_worker_logs(poll_source):
    body = poll_source[poll_source.index("function Invoke-MailboxOnce"):poll_source.index("function Read-JsonFile")]
    assert "if ($code -ne 0)" in body
    assert "Publish-Diagnostics -Repo $Repo -Branch $Branch -Label 'mailbox-process'" in body
    assert "mailbox-call.log" in poll_source
    assert "mailbox-{0}.log" in poll_source


def test_watchdog_recovers_a_stale_mailbox_without_the_poll_child(watchdog_source):
    body = watchdog_source[watchdog_source.index("function Repair-StalledMailbox"):watchdog_source.index("function Inspect-PollHealth")]
    for token in ("[int]$StaleMinutes = 30", "[int]$RetryMinutes = 15", "Get-MailboxAgeMinutes -Repo $Repo",
                  "mailbox-recovery.json", "Test-MailboxProcessRunning -KnownPid $knownPid",
                  "Start-Process -FilePath $exe", "-NoNewWindow -PassThru", "-RedirectStandardOutput $out",
                  "-RedirectStandardError $err", "-NonInteractive", "-Quiet", "previous_report_age_minutes"):
        assert token in body, token
    assert "Repair-StalledMailbox -Repo $repo -Branch $branch" in watchdog_source
    assert "mailbox_enabled" in watchdog_source
    assert "mailbox_jobs_per_poll" in watchdog_source
    assert "-ConfigPath $ConfigPath" in watchdog_source


def test_watchdog_only_trusts_its_own_ledgers_and_publishes_direct_recovery_once(watchdog_source):
    age = watchdog_source[watchdog_source.index("function Get-MailboxAgeMinutes"):watchdog_source.index("function Test-MailboxProcessRunning")]
    assert "mailbox-last.json" in age and "hub_mailbox.json" in age
    assert "$ledgerHost -ne $env:COMPUTERNAME" in age
    assert "Measure-Object -Minimum" in age
    publish = watchdog_source[watchdog_source.index("function Publish-RecoveredMailbox"):watchdog_source.index("function Repair-StalledMailbox")]
    assert "$generated -eq $published" in publish
    assert "[datetimeoffset]::Parse($generated) -lt [datetimeoffset]::Parse($started)" in publish
    assert "'commit', '--only'" in publish
    assert "'push', 'origin', ('HEAD:' + $Branch)" in publish
    assert "'rebase', '--abort'" in publish


def test_poll_skips_a_worker_already_started_by_watchdog(poll_source):
    body = poll_source[poll_source.index("function Test-MailboxWorkerRunning"):poll_source.index("function Read-JsonFile")]
    assert "Get-CimInstance Win32_Process" in body
    assert "Get-WmiObject Win32_Process" in body
    assert "Invoke-CgmdMailbox\\.ps1" in body
    assert "if (Test-MailboxWorkerRunning)" in body
    assert body.index("if (Test-MailboxWorkerRunning)") < body.index("Invoke-MailboxProcess -Worker")


def test_idle_worker_refreshes_remote_liveness_hourly_not_every_minute(poll_source):
    body = poll_source[poll_source.index("function Invoke-MailboxOnce"):poll_source.index("function Read-JsonFile")]
    assert "$previousAge -lt 0 -or $previousAge -ge 60" in body
    assert "$previousHost -ne $env:COMPUTERNAME" in body
    assert "$unchanged = $false" in body
    assert "if (-not $unchanged)" in body


def test_worker_exclusive_lock_prevents_poll_watchdog_races():
    source = _read(MAILBOX)
    assert "mailbox-run.lock" in source
    assert "[System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')" in source
    assert "$failure.InnerException" in source
    assert "$native -eq 32 -or $native -eq 33" in source
    assert "exit 7" in source
    assert "$script:MailboxLock.Dispose()" in source
    assert source.index("$script:MailboxLock.Dispose()") > source.index("$script:LastPath -Data")


def test_tailscale_bootstrap_reuses_the_existing_job_and_never_force_pushes():
    raw = open(RECOVERY, "rb").read()
    raw.decode("ascii")
    source = _read(RECOVERY)
    for token in ("arena/90e5f729-0fuye", "20261214T113555-g000", "hub/mailbox", "Get-Receipt",
                  "request.schema -ne 'cgmd.mailbox.request.v1'", "request.id -ne $TargetJob",
                  "request.kind -ne 'deskfix'", "request.args.branch -ne $TargetBranch",
                  "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $worker",
                  "-Ref $MailboxRef -MaxJobs 1", "no new job will be queued", "GIT_TERMINAL_PROMPT"):
        assert token in source, token
    assert "push --force" not in source
    assert "reset --hard" not in source
    assert "checkout" not in source


def test_the_bootstrap_installs_the_watchdog_task():
    source = _read(BOOTSTRAP)
    assert "Register-CgmdWatchdogTask.ps1" in source
    assert "CGMD-Hub-Watchdog" in source


# ---------------------------------------------------------------------------
# deskfix: one queued job has to repair the whole machine
# ---------------------------------------------------------------------------
def test_deskfix_runs_the_full_self_heal_pass():
    source = _read(MAILBOX)
    assert "Invoke-CgmdWatchdog.ps1" in source
    body = source[source.index("function Invoke-JobDeskfix"):]
    assert "-Force" in body[:body.index("function Invoke-JobShell")]
    assert "selfheal" in body[:body.index("function Invoke-JobShell")]


def test_restart_panel_records_why_it_failed():
    """'panel DOWN' with no reason is what made this unfixable from a phone."""
    source = _read(MAILBOX)
    start = source.index("function Restart-Panel")
    body = source[start:start + 6000]
    assert "$script:PanelAttempts" in body
    assert "arena-desk-panel" in body
    assert "launch_panel.ps1" in body
    assert "server.py" in body
    assert "Get-NetTCPConnection" in body


# ---------------------------------------------------------------------------
# the off-machine workflow
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def workflow():
    with open(WORKFLOW, encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    document["_on"] = document.get(True) or document.get("on")
    return document


def _runs(workflow):
    steps = workflow["jobs"]["watch"]["steps"]
    return "\n".join(step.get("run", "") for step in steps)


def test_the_watchdog_is_on_a_schedule_and_can_be_poked_by_hand(workflow):
    cron = workflow["_on"]["schedule"][0]["cron"]
    assert len(cron.split()) == 5
    assert "workflow_dispatch" in workflow["_on"]
    assert workflow["permissions"] == {"contents": "write"}
    # a heal in flight must not be cancelled by the next tick
    assert workflow["concurrency"]["cancel-in-progress"] is False


def test_it_checks_before_it_heals(workflow):
    text = _runs(workflow)
    assert "core.desk_watchdog check --json" in text
    heal = [step for step in workflow["jobs"]["watch"]["steps"]
            if "core.desk_watchdog heal" in step.get("run", "")]
    assert heal, "no heal step"
    assert heal[0]["if"].startswith("steps.check.outputs.verdict != 'alive'")
    # check must not fail the run: 10/11/12 are the diagnosis
    check = [step for step in workflow["jobs"]["watch"]["steps"]
             if step.get("id") == "check"][0]
    assert check["continue-on-error"] is True


def test_it_never_opens_a_shell_and_never_deploys_code(workflow):
    text = _runs(workflow).lower()
    assert "allow_shell" not in text
    assert "run shell" not in text
    assert "push --force" not in text      # deployment stays with desk-zero-touch


def test_the_scheduled_checkout_falls_back_to_a_branch_that_carries_the_module(workflow):
    """The default branch is old; the watchdog reads refs, so any tree with the
    file works - but only if the run notices the file is missing."""
    text = _runs(workflow)
    assert "core/desk_watchdog.py" in text
    assert "git cat-file -e" in text
    assert "git switch" in text


def test_the_poll_can_be_registered_to_run_without_a_logged_on_user():
    """A powered-on machine at the lock screen polls nothing at all.

    2026-12-07: the desk was switched on and stayed silent, because the poll task
    is logon type Interactive and only starts after somebody logs in - and the
    display was flickering, so nobody could.  -RunWithoutLogon switches the task
    to S4U and adds an AtStartup trigger; the default stays Interactive because
    that is the configuration the pinned desk link was verified with.
    """
    source = open(POLL_REGISTRAR, encoding="utf-8").read()
    assert "[switch]$RunWithoutLogon" in source
    assert "$logonType = 'S4U'" in source
    assert "New-ScheduledTaskTrigger -AtStartup" in source
    assert "registered with S4U" in source
    # the default must not change silently
    assert "$logonType = 'Interactive'" in source


def test_registering_the_poll_task_can_never_leave_the_machine_without_one():
    """2026-12-07: the re-registration failed on WORKGROUP\\bni (0x80070534) and
    the machine was left with no CGMD-Hub-Poll task at all, because the old task
    had been unregistered first.  Replace in one call, resolve the account from
    the token, and fall back to the logon type that used to work."""
    source = open(POLL_REGISTRAR, encoding="utf-8").read()
    assert "Unregister-ScheduledTask" not in source
    assert "-Force | Out-Null" in source
    assert "WindowsIdentity]::GetCurrent().Name" in source
    assert "$effectiveLogon -ne 'S4U'" in source
    assert "falling back to Interactive" in source
    assert "is not registered after two attempts" in source
