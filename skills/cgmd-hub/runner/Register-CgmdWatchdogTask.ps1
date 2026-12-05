#Requires -Version 5.1
<#
.SYNOPSIS
    Register (or re-register) the silent 5-minute repair task, CGMD-Hub-Watchdog.

.DESCRIPTION
    CGMD-Hub-Poll is the product; this task is the reason the product comes back
    by itself.  It runs Invoke-CgmdWatchdog.ps1, which checks that the poll task
    still exists, is enabled and has actually run, breaks a poll lock left behind
    by a killed poll, keeps the machine from sleeping on AC, keeps the Arena Desk
    panel listening on :18765, and answers any heal request that arrived on the
    branch (results/status/desk_heal_request.json).

    Why a *second* task instead of more logic inside the first one:
      * a task that cannot start cannot repair anything - when CGMD-Hub-Poll is
        missing, disabled, or wedged, only an independent timer can notice;
      * after a reboot the poll task's repetition trigger may not fire until the
        user logs in, while this one also carries an AtLogOn trigger;
      * WakeToRun is set here, so a scheduled wake still gets a repair pass.

    Settings applied on purpose (same reasoning as Register-CgmdHubTask.ps1):
      * repetition every -IntervalSeconds forever (default 300 s)
      * AtLogOn trigger, so a rebooted machine is watched from the first login
      * StartWhenAvailable          - catch up after sleep / reboot
      * MultipleInstances = Ignore  - a repair pass is idempotent, never overlap
      * ExecutionTimeLimit = 0      - a pass waits for the panel, at most ~40 s
      * WakeToRun = true            - waking the machine is allowed
      * RunLevel = Limited          - no UAC prompt, no elevation needed

.PARAMETER TaskName
    Scheduled task name, default CGMD-Hub-Watchdog.

.PARAMETER IntervalSeconds
    Repair period, default 300 (5 minutes).

.PARAMETER SkipFirstRun
    Do not launch one hidden validation pass immediately.

.EXAMPLE
    .\Register-CgmdWatchdogTask.ps1
#>
[CmdletBinding()]
param(
    [string]$TaskName = 'CGMD-Hub-Watchdog',
    [int]$IntervalSeconds = 300,
    [switch]$UseWrapperExe,
    [string]$WscriptPath = '',
    [switch]$SkipFirstRun
)

$ErrorActionPreference = 'Stop'
$hubRoot = Split-Path -Parent $PSScriptRoot
$runnerDir = $PSScriptRoot
$logDir = Join-Path $hubRoot 'logs'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$logFile = Join-Path $logDir ('register-watchdog-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))

function Write-RegLog {
    param([string]$Message)
    $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Write-Host $line
    try {
        [System.IO.File]::AppendAllText($logFile, $line + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
}

$watchScript = Join-Path $runnerDir 'Invoke-CgmdWatchdog.ps1'
$vbsScript = Join-Path $runnerDir 'CgmdWatchdog.vbs'
$wrapperExe = Join-Path $runnerDir 'CGMDHub.exe'

if (-not (Test-Path -LiteralPath $watchScript)) { throw "missing $watchScript" }
if (-not (Test-Path -LiteralPath $vbsScript)) { throw "missing $vbsScript" }

if (-not $WscriptPath) {
    $WscriptPath = Join-Path $env:SystemRoot 'System32\wscript.exe'
}
if (-not (Test-Path -LiteralPath $WscriptPath)) { $WscriptPath = 'wscript.exe' }

# --- choose a silent action (identical shapes to the poll task) -------------
if ($UseWrapperExe -and (Test-Path -LiteralPath $wrapperExe)) {
    $action = New-ScheduledTaskAction -Execute $wrapperExe -Argument ('--script "{0}"' -f $watchScript)
    Write-RegLog ("action: {0}" -f $wrapperExe)
} else {
    if ($UseWrapperExe) {
        Write-RegLog 'CGMDHub.exe not built yet, falling back to wscript.exe (also windowless)'
    }
    $action = New-ScheduledTaskAction -Execute $WscriptPath -Argument ('"{0}"' -f $vbsScript)
    Write-RegLog ("action: {0} `"{1}`"" -f $WscriptPath, $vbsScript)
}

# --- triggers: every N seconds forever, plus the first login after a reboot --
$next = (Get-Date).AddMinutes(1)
$trigger = New-ScheduledTaskTrigger -Once -At $next
try {
    $trigger.Repetition = (New-ScheduledTaskTrigger -Once -At $next `
        -RepetitionInterval (New-TimeSpan -Seconds $IntervalSeconds) `
        -RepetitionDuration (New-TimeSpan -Days 3650)).Repetition
} catch {
    Write-RegLog ('repetition trigger not applied: ' + $_.Exception.Message)
}

$triggers = @($trigger)
$user = ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME)
try {
    $triggers += ,(New-ScheduledTaskTrigger -AtLogOn -User $user)
    Write-RegLog 'AtLogOn trigger added (a rebooted machine is watched from the first login)'
} catch {
    Write-RegLog ('AtLogOn trigger not applied: ' + $_.Exception.Message)
}

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances Ignore -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
$settings.DisallowStartIfOnBatteries = $false
$settings.StopIfGoingOnBatteries = $false
try {
    # A sleeping desk is a silent desk: allow the timer to wake the machine.
    $settings.WakeToRun = $true
} catch {
    Write-RegLog ('WakeToRun not applied: ' + $_.Exception.Message)
}

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$description = 'CGMD-Engine hub watchdog: silent repair pass every {0}s (poll task, power plan, panel, heal requests).' -f $IntervalSeconds

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-RegLog ("existing task '{0}' found, replacing" -f $TaskName)
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Settings $settings `
    -Principal $principal -Description $description | Out-Null

Write-RegLog ("registered task '{0}' (every {1}s, AtLogOn + repetition, WakeToRun, logon type Interactive, run level Limited)" -f $TaskName, $IntervalSeconds)

# --- immediate validation run (hidden) --------------------------------------
if (-not $SkipFirstRun) {
    Write-RegLog 'starting one silent validation pass now'
    if (Test-Path -LiteralPath $wrapperExe -and $UseWrapperExe) {
        Start-Process -FilePath $wrapperExe -ArgumentList ('--script "{0}"' -f $watchScript) -WindowStyle Hidden | Out-Null
    } else {
        Start-Process -FilePath $WscriptPath -ArgumentList ('"{0}"' -f $vbsScript) -WindowStyle Hidden | Out-Null
    }
    Write-RegLog 'validation pass launched (check logs\watchdog-*.log in ~30 s)'
}

Write-RegLog ('done. verify with: Get-ScheduledTask -TaskName {0} | Get-ScheduledTaskInfo' -f $TaskName)