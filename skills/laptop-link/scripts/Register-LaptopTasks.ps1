#Requires -Version 5.1
<#
.SYNOPSIS
    One-shot link of THIS Windows laptop as a 0fuye git-mailbox worker.

.DESCRIPTION
    Idempotent: run again to repair. It does NOT duplicate worker logic; it
    calls the two Register scripts from the pinned checkout, then applies
    laptop power settings (lid + AC timeouts). Run once in an elevated
    PowerShell. After ~2 minutes, tools/desk.py doctor must show this
    machine's name as host. Single-worker rule: only one machine may poll
    the pinned branch at a time - hand over first (see runbook).

.PARAMETER RepoPath
    Local clone of hukeying85-ux/0fuye on the pinned branch.
#>
[CmdletBinding()]
param(
    [string]$RepoPath = 'C:\cgmd\0fuye'
)
$ErrorActionPreference = 'Stop'

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Warning 'not elevated: task registration may fail; re-run in an elevated PowerShell.'
}

$runner = Join-Path $RepoPath 'skills\cgmd-hub\runner'
$regPoll = Join-Path $runner 'Register-CgmdHubTask.ps1'
$regDog = Join-Path $runner 'Register-CgmdWatchdogTask.ps1'
if (-not (Test-Path $regPoll)) {
    throw ('worker not deployed here: ' + $regPoll + ' missing. Clone the pinned branch first.')
}
if (-not (Test-Path $regDog)) {
    throw ('worker not deployed here: ' + $regDog + ' missing. Clone the pinned branch first.')
}

Write-Host '[1/3] registering CGMD-Hub-Poll (60s) ...'
& $regPoll -IntervalSeconds 60
Write-Host '[2/3] registering CGMD-Hub-Watchdog (5m) ...'
& $regDog -IntervalSeconds 300
Write-Host '[3/3] laptop power: lid-close (AC) = do nothing, sleep/hibernate (AC) = never ...'
& powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0 | Out-Null
& powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP STANDBYIDLE 0 | Out-Null
& powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE 0 | Out-Null
& powercfg /setactive SCHEME_CURRENT | Out-Null

Write-Host ''
Write-Host 'done. verify on this laptop:'
Write-Host '  Get-ScheduledTask -TaskName CGMD-Hub-* | Format-Table TaskName, State'
Write-Host 'then from the clone, within ~2 minutes:'
Write-Host '  python tools/desk.py doctor   # host must be this laptop, alive true'
Write-Host 'needs auto-login: Interactive tasks do not run at the logon screen.'
