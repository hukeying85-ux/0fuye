#Requires -Version 5.1
<#
.SYNOPSIS
    The desk's own repair brain: revive the poll task, keep the machine awake,
    keep the panel up, and answer a heal request that arrived from outside.

.DESCRIPTION
    Three ways in, one code path:

      1. scheduled task ``CGMD-Hub-Watchdog`` every 300 s (Register-CgmdWatchdogTask.ps1)
         - light checks, repairs what is broken, publishes only when it changed;
      2. ``Invoke-CgmdPoll.ps1 -FromPoll`` - the poll loop calls this once per
         cycle to make sure the watchdog task itself still exists;
      3. ``-HealRequestPath results\status\desk_heal_request.json`` - a file that
         anybody with repo write access (the desk-watchdog workflow, a session
         through it) drops on the polled branch.  This is the channel that works
         when the *mailbox worker* is the broken part, because the poll loop reads
         it before it ever calls the worker.  The answer goes to
         ``results\status\desk_heal_ack.json`` and the request is deleted.

    What it repairs (every action is idempotent, every failure is recorded):

      poll-task     CGMD-Hub-Poll missing / disabled / never ran  -> re-register,
                    enable, start it
      watchdog-task CGMD-Hub-Watchdog missing                     -> re-register
      poll-lock     state\poll.lock left by a killed poll         -> break it
      power         standby-timeout-ac / hibernate-timeout-ac     -> 0 (never),
                    because a sleeping machine is a silent machine and no
                    external watchdog can boot it
      panel         127.0.0.1:18765 not answering                 -> start
                    arena-desk-panel, else code\panel\launch_panel.ps1

    Nothing is ever printed: this runs from wscript.exe (CgmdWatchdog.vbs), a
    GUI-subsystem host with no console at all.

.PARAMETER FromPoll
    Called by the poll loop: skip the panel launch and the power plan unless
    -Force is also given (the poll runs every 60 s, the power plan is hourly).

.PARAMETER Force
    Repair everything this run is allowed to touch, including the panel.

.PARAMETER HealRequestPath
    Answer a cgmd.desk.heal.v1 request and write the ack next to it.

.PARAMETER Quiet
    No console output even when a human starts it by hand.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File Invoke-CgmdWatchdog.ps1 -Force
#>
[CmdletBinding()]
param(
    [string]$ConfigPath,
    [switch]$FromPoll,
    [switch]$Force,
    [string]$HealRequestPath = '',
    [string]$AckPath = '',
    [switch]$Quiet,
    [int]$PowerThrottleMinutes = 60,
    [int]$PublishThrottleMinutes = 10
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$script:HubRoot = Split-Path -Parent $PSScriptRoot
$script:StateDir = Join-Path $script:HubRoot 'state'
$script:LogDir = Join-Path $script:HubRoot 'logs'
$script:LockPath = Join-Path $script:StateDir 'watchdog.lock'
$script:StatePath = Join-Path $script:StateDir 'watchdog-state.json'
$script:PowerStampPath = Join-Path $script:StateDir 'power-last.txt'
$script:Checks = @()
$script:Repaired = @()
$script:Topic = 'arena-beacon-95bc796a66'

foreach ($dir in @($script:StateDir, $script:LogDir)) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}

# ---------------------------------------------------------------------------
# helpers (same shapes as Invoke-CgmdPoll.ps1: one vocabulary, two scripts)
# ---------------------------------------------------------------------------
function Get-BeijingStamp {
    $utc = [DateTime]::UtcNow
    foreach ($id in @('China Standard Time', 'Asia/Shanghai')) {
        try {
            $tz = [System.TimeZoneInfo]::FindSystemTimeZoneById($id)
            return [System.TimeZoneInfo]::ConvertTimeFromUtc($utc, $tz).ToString('yyyy-MM-ddTHH:mm:sszzz')
        } catch { continue }
    }
    return $utc.AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
}

function Write-WatchLog {
    param([string]$Message, [string]$Level = 'INFO')
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    $line = '{0} [{1}] {2}' -f $stamp, $Level, $Message
    $file = Join-Path $script:LogDir ('watchdog-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))
    try {
        [System.IO.File]::AppendAllText($file, $line + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
    if (-not $Quiet) { Write-Host $line }
}

function Read-JsonFile {
    param([string]$Path)
    if (-not $Path) { return $null }
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $raw = ''
    try { $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8) } catch { return $null }
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    try { return ($raw | ConvertFrom-Json) } catch {
        Write-WatchLog ('ignoring a file that is not JSON: ' + $Path) 'WARN'
        return $null
    }
}

function Write-JsonFile {
    param([string]$Path, $Data)
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $json = $Data | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText($Path, $json, (New-Object System.Text.UTF8Encoding($false)))
}

function Get-Property {
    param($Object, [string]$Name, $Default = $null)
    if ($null -eq $Object) { return $Default }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $Default }
    if ($null -eq $prop.Value) { return $Default }
    return $prop.Value
}

function Get-HubConfig {
    param([string]$Path)
    $candidates = @()
    if ($Path) { $candidates += $Path }
    $candidates += (Join-Path $script:HubRoot 'config\cgmd_hub.local.json')
    $candidates += (Join-Path $script:HubRoot 'config\cgmd_hub.json')
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            $cfg = Read-JsonFile -Path $candidate
            if ($null -ne $cfg) { return $cfg }
        }
    }
    throw 'no hub config found; run bootstrap_desktop.ps1 first'
}

function Invoke-Git {
    param([string]$Repo, [string[]]$GitArgs)
    $all = @('-C', $Repo) + $GitArgs
    $output = & git @all 2>&1
    $code = $LASTEXITCODE
    return [pscustomobject]@{
        Code   = $code
        Output = (($output | ForEach-Object { "$_" }) -join [Environment]::NewLine).Trim()
    }
}

function Invoke-Captured {
    # Runs one command line through cmd.exe and returns its exit code.  A
    # temporary .cmd keeps PowerShell out of the quoting game entirely.
    param([string]$CommandLine, [string]$OutFile, [int]$TimeoutSeconds = 120)
    $cmdFile = Join-Path $script:StateDir 'watchdog-call.cmd'
    $content = '@echo off' + [Environment]::NewLine + $CommandLine + ' > "' + $OutFile + '" 2>&1' +
               [Environment]::NewLine + 'echo CGMD_EXIT_CODE=%ERRORLEVEL% >> "' + $OutFile + '"' + [Environment]::NewLine
    [System.IO.File]::WriteAllText($cmdFile, $content, [System.Text.Encoding]::ASCII)
    $proc = Start-Process -FilePath $env:ComSpec -ArgumentList ('/d /c ""{0}""' -f $cmdFile) -NoNewWindow -PassThru
    if (-not $proc.WaitForExit($TimeoutSeconds * 1000)) {
        try { & taskkill.exe /F /T /PID $proc.Id 2>&1 | Out-Null } catch { }
        return -1
    }
    if (Test-Path -LiteralPath $OutFile) {
        try {
            $text = [System.IO.File]::ReadAllText($OutFile, [System.Text.Encoding]::UTF8)
            $match = [regex]::Match($text, 'CGMD_EXIT_CODE=(-?\d+)')
            if ($match.Success) { return [int]$match.Groups[1].Value }
        } catch { }
    }
    return $proc.ExitCode
}

function Send-Beacon {
    param([string]$Title, [string]$Message, [string[]]$Tags = @('desktop_computer'), [string]$Topic = '')
    $sender = Join-Path $PSScriptRoot 'Send-CgmdBeacon.ps1'
    if (-not (Test-Path -LiteralPath $sender)) { return }
    try {
        $arguments = @('-Topic', $(if ($Topic) { $Topic } else { $script:Topic }),
                       '-Title', $Title, '-Message', $Message, '-Tags', $Tags, '-Quiet')
        & $sender @arguments | Out-Null
    } catch {
        Write-WatchLog ('beacon error: ' + $_.Exception.Message) 'WARN'
    }
}

function Add-Check {
    param([string]$Name, [string]$Status, [string]$Detail, [double]$Seconds = 0)
    $record = [ordered]@{ name = $Name; status = $Status; detail = $Detail; seconds = [math]::Round($Seconds, 2) }
    $script:Checks += ,(New-Object -TypeName psobject -Property $record)
    if ($Status -eq 'repaired') { $script:Repaired += $Name }
    $level = 'INFO'
    if ($Status -eq 'repaired') { $level = 'WARN' }
    if ($Status -eq 'broken') { $level = 'ERROR' }
    Write-WatchLog ('{0}: {1} | {2}' -f $Name, $Status, $Detail) $level
}

function Open-WatchdogLock {
    # One watchdog at a time, and never at the price of a permanent wedge: a
    # killed watchdog used to leave the lock behind exactly like the poll's did.
    param([int]$StaleMinutes = 20)
    try {
        return [System.IO.File]::Open($script:LockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    } catch { }
    $age = 0.0
    try { $age = ((Get-Date) - (Get-Item -LiteralPath $script:LockPath).LastWriteTime).TotalMinutes } catch { }
    if ($age -lt $StaleMinutes) { return $null }
    Write-WatchLog ('breaking a stale watchdog lock, age {0:N1} min' -f $age) 'WARN'
    Remove-Item -LiteralPath $script:LockPath -Force -ErrorAction SilentlyContinue
    try {
        return [System.IO.File]::Open($script:LockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    } catch {
        return $null
    }
}

# ---------------------------------------------------------------------------
# the repairs
# ---------------------------------------------------------------------------
function Repair-PollTask {
    # The 60 s poll is the whole product.  If its scheduled task is missing,
    # disabled, or has not run in half an hour while the machine is up, the desk
    # is silent no matter how healthy the hardware is.
    param([int]$StaleMinutes = 30)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $name = 'CGMD-Hub-Poll'
    try {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($null -eq $task) {
            $registrar = Join-Path $PSScriptRoot 'Register-CgmdHubTask.ps1'
            if (-not (Test-Path -LiteralPath $registrar)) {
                Add-Check -Name 'poll-task' -Status 'broken' -Detail 'task missing and Register-CgmdHubTask.ps1 is not in the tree' -Seconds $watch.Elapsed.TotalSeconds
                return
            }
            $log = Join-Path $script:StateDir 'register-poll.log'
            $line = 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $registrar + '" -SkipFirstRun'
            $code = Invoke-Captured -CommandLine $line -OutFile $log -TimeoutSeconds 300
            if ($code -eq 0) {
                Add-Check -Name 'poll-task' -Status 'repaired' -Detail ('task was missing, re-registered (exit {0})' -f $code) -Seconds $watch.Elapsed.TotalSeconds
                Send-Beacon -Title '[CGMD] self-heal: poll task' -Message ('CGMD-Hub-Poll was missing on ' + $env:COMPUTERNAME + ' and has been re-registered') -Tags @('warning', 'wrench')
            } else {
                Add-Check -Name 'poll-task' -Status 'broken' -Detail ('task missing, re-registration exited {0}' -f $code) -Seconds $watch.Elapsed.TotalSeconds
            }
            return
        }
        $state = [string]$task.State
        if ($state -eq 'Disabled') {
            Enable-ScheduledTask -TaskName $name -ErrorAction Stop | Out-Null
            Add-Check -Name 'poll-task' -Status 'repaired' -Detail 'task was Disabled, enabled' -Seconds $watch.Elapsed.TotalSeconds
            $state = 'Ready'
        }
        # "never ran" and "ran long ago" both mean the same thing from outside:
        # the hub is not polling.  LastTaskResult 267011 is 0x41303 = "the task
        # has not yet run", which is NOT a failure - it is an absent trigger.
        $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
        $lastRun = Get-Property $info 'LastRunTime' $null
        $lastResult = Get-Property $info 'LastTaskResult' $null
        $ageMinutes = -1.0
        if ($lastRun -is [datetime] -and $lastRun.Year -gt 2000) {
            $ageMinutes = ((Get-Date) - $lastRun).TotalMinutes
        }
        if ($ageMinutes -ge 0 -and $ageMinutes -lt $StaleMinutes) {
            Add-Check -Name 'poll-task' -Status 'ok' -Detail ('{0}, last run {1:N1} min ago (result {2})' -f $state, $ageMinutes, $lastResult) -Seconds $watch.Elapsed.TotalSeconds
            return
        }
        Start-ScheduledTask -TaskName $name -ErrorAction Stop
        Add-Check -Name 'poll-task' -Status 'repaired' -Detail ('last run {0:N1} min ago (result {1}), started now' -f $ageMinutes, $lastResult) -Seconds $watch.Elapsed.TotalSeconds
        Send-Beacon -Title '[CGMD] self-heal: poll task' -Message ('CGMD-Hub-Poll had not run for {0:N0} min on ' + $env:COMPUTERNAME + '; started it' -f $ageMinutes) -Tags @('warning', 'wrench')
    } catch {
        Add-Check -Name 'poll-task' -Status 'broken' -Detail $_.Exception.Message -Seconds $watch.Elapsed.TotalSeconds
    }
}

function Repair-WatchdogTask {
    # The healer must heal itself: if this task disappeared, nobody would notice
    # until the poll died too.  Re-registering is cheap and idempotent.
    param([int]$IntervalSeconds = 300)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $name = 'CGMD-Hub-Watchdog'
    try {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            if ([string]$task.State -eq 'Disabled') {
                Enable-ScheduledTask -TaskName $name -ErrorAction Stop | Out-Null
                Add-Check -Name 'watchdog-task' -Status 'repaired' -Detail 'was Disabled, enabled' -Seconds $watch.Elapsed.TotalSeconds
            } else {
                Add-Check -Name 'watchdog-task' -Status 'ok' -Detail ('present, state ' + $task.State) -Seconds $watch.Elapsed.TotalSeconds
            }
            return
        }
        $registrar = Join-Path $PSScriptRoot 'Register-CgmdWatchdogTask.ps1'
        if (-not (Test-Path -LiteralPath $registrar)) {
            Add-Check -Name 'watchdog-task' -Status 'broken' -Detail 'task missing and Register-CgmdWatchdogTask.ps1 is not in the tree' -Seconds $watch.Elapsed.TotalSeconds
            return
        }
        $log = Join-Path $script:StateDir 'register-watchdog.log'
        $line = 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $registrar + '" -IntervalSeconds ' + $IntervalSeconds + ' -SkipFirstRun'
        $code = Invoke-Captured -CommandLine $line -OutFile $log -TimeoutSeconds 300
        if ($code -eq 0) {
            Add-Check -Name 'watchdog-task' -Status 'repaired' -Detail ('task was missing, re-registered every ' + $IntervalSeconds + ' s (exit {0})' -f $code) -Seconds $watch.Elapsed.TotalSeconds
        } else {
            Add-Check -Name 'watchdog-task' -Status 'broken' -Detail ('task missing, re-registration exited {0}' -f $code) -Seconds $watch.Elapsed.TotalSeconds
        }
    } catch {
        Add-Check -Name 'watchdog-task' -Status 'broken' -Detail $_.Exception.Message -Seconds $watch.Elapsed.TotalSeconds
    }
}

function Stop-StalePollProcesses {
    # poll.pid can disappear while the PowerShell child still holds poll.lock
    # open.  On Windows Remove-Item then reports success to the caller's error
    # stream but the lock survives, so every later poll exits with "another
    # poll is running".  Kill only processes whose command line is the poll
    # entry point; never touch the watchdog or unrelated PowerShell sessions.
    $selfId = $PID
    $procs = @()
    try {
        $procs = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
            $_.ProcessId -ne $selfId -and
            $_.Name -in @('powershell.exe', 'pwsh.exe', 'CGMDHub.exe', 'wscript.exe') -and
            ($_.CommandLine -match 'Invoke-CgmdPoll\.ps1' -or $_.CommandLine -match 'CgmdPoll\.vbs')
        })
    } catch {
        return @()
    }
    $killed = @()
    foreach ($name in @('powershell.exe', 'pwsh.exe', 'CGMDHub.exe', 'wscript.exe')) {
        foreach ($proc in @($procs | Where-Object { $_.Name -eq $name })) {
            try {
                Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
                $killed += ('{0}:{1}' -f $proc.Name, $proc.ProcessId)
            } catch { }
        }
    }
    if ($killed.Count -gt 0) { Start-Sleep -Milliseconds 750 }
    return $killed
}

function Repair-PollLock {
    # A poll killed by the watchdog (or by a reboot mid-run) leaves poll.lock
    # behind; the poll breaks it itself, but only once it is allowed to start.
    # If the file is held by a wedged poll process, stop that process first.
    param([int]$StaleMinutes = 45, [int]$OrphanMinutes = 2)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $lock = Join-Path $script:StateDir 'poll.lock'
    if (-not (Test-Path -LiteralPath $lock)) {
        Add-Check -Name 'poll-lock' -Status 'ok' -Detail 'no poll lock' -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $age = 0.0
    try { $age = ((Get-Date) - (Get-Item -LiteralPath $lock).LastWriteTime).TotalMinutes } catch { }
    $holder = Read-JsonFile -Path (Join-Path $script:StateDir 'poll.pid')
    $holderPid = [int](Get-Property $holder 'pid' 0)
    $alive = $false
    if ($holderPid -gt 0) { $alive = $null -ne (Get-Process -Id $holderPid -ErrorAction SilentlyContinue) }
    if ($age -ge $StaleMinutes -or ($holderPid -gt 0 -and -not $alive -and $age -ge $OrphanMinutes)) {
        Remove-Item -LiteralPath $lock -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $lock) {
            $killed = @(Stop-StalePollProcesses)
            Remove-Item -LiteralPath $lock -Force -ErrorAction SilentlyContinue
        } else {
            $killed = @()
        }
        Remove-Item -LiteralPath (Join-Path $script:StateDir 'poll.pid') -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $lock)) {
            $detail = ('holder pid {0} alive={1}, lock was {2:N1} min old, removed' -f $holderPid, $alive, $age)
            if ($killed.Count -gt 0) { $detail += (', stopped ' + ($killed -join ',')) }
            Add-Check -Name 'poll-lock' -Status 'repaired' -Detail $detail -Seconds $watch.Elapsed.TotalSeconds
            return
        }
        Add-Check -Name 'poll-lock' -Status 'broken' -Detail ('lock is {0:N1} min old and still held after process cleanup' -f $age) -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    Add-Check -Name 'poll-lock' -Status 'ok' -Detail ('holder pid {0} alive={1}, age {2:N1} min' -f $holderPid, $alive, $age) -Seconds $watch.Elapsed.TotalSeconds
}

function Repair-PowerPlan {
    # A desktop that sleeps is a desktop that stops answering, and nothing off
    # the machine can boot it.  Never sleeping on AC costs nothing here: the box
    # is a GPU hub, it is supposed to be on.
    param([int]$ThrottleMinutes = 60)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try {
        $last = ''
        if (Test-Path -LiteralPath $script:PowerStampPath) {
            $last = [System.IO.File]::ReadAllText($script:PowerStampPath).Trim()
        }
        if ($last) {
            $stamp = [datetime]::MinValue
            if ([datetime]::TryParse($last, [ref]$stamp)) {
                $age = ((Get-Date) - $stamp).TotalMinutes
                if ($age -lt $ThrottleMinutes) {
                    Add-Check -Name 'power' -Status 'ok' -Detail ('checked {0:N0} min ago, AC sleep stays off' -f $age) -Seconds $watch.Elapsed.TotalSeconds
                    return
                }
            }
        }
        $out = Join-Path $script:StateDir 'power-check.log'
        $parts = @()
        foreach ($target in @('standby-timeout-ac', 'hibernate-timeout-ac')) {
            $parts += ('powercfg.exe /change ' + $target + ' 0')
        }
        $parts += 'powercfg.exe /change standby-timeout-dc 0'
        $code = Invoke-Captured -CommandLine ($parts -join ' & ') -OutFile $out -TimeoutSeconds 90
        [System.IO.File]::WriteAllText($script:PowerStampPath, (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), (New-Object System.Text.UTF8Encoding($false)))
        if ($code -eq 0) {
            Add-Check -Name 'power' -Status 'repaired' -Detail 'standby/hibernate timeouts on AC and DC set to 0 (never); a sleeping desk is a silent desk' -Seconds $watch.Elapsed.TotalSeconds
        } elseif ($code -eq -1) {
            Add-Check -Name 'power' -Status 'broken' -Detail 'powercfg timed out' -Seconds $watch.Elapsed.TotalSeconds
        } else {
            $tail = ''
            if (Test-Path -LiteralPath $out) {
                try { $tail = ([System.IO.File]::ReadAllLines($out) | Select-Object -Last 2) -join ' | ' } catch { }
            }
            # A non-elevated powercfg can be refused; that is a warning, not a
            # failure of the watch itself.
            Add-Check -Name 'power' -Status 'warn' -Detail ('powercfg exited {0}: {1}' -f $code, $tail.Substring(0, [math]::Min(160, $tail.Length))) -Seconds $watch.Elapsed.TotalSeconds
        }
    } catch {
        Add-Check -Name 'power' -Status 'warn' -Detail $_.Exception.Message -Seconds $watch.Elapsed.TotalSeconds
    }
}

function Test-PanelUp {
    param([int]$Port = 18765)
    try {
        $probe = Invoke-WebRequest -Uri ('http://127.0.0.1:' + $Port + '/api/state') -TimeoutSec 5 -UseBasicParsing -ErrorAction Stop
        return ($probe.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Repair-Panel {
    param([int]$Port = 18765)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    if (Test-PanelUp -Port $Port) {
        Add-Check -Name 'panel' -Status 'ok' -Detail ('127.0.0.1:' + $Port + ' answering') -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $attempts = @()
    try {
        $task = Get-ScheduledTask -TaskName 'arena-desk-panel' -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            Start-ScheduledTask -TaskName 'arena-desk-panel' -ErrorAction Stop
            $attempts += 'arena-desk-panel started'
        } else {
            $attempts += 'arena-desk-panel task missing'
        }
    } catch { $attempts += ('task start failed: ' + $_.Exception.Message) }
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        Start-Sleep -Seconds 2
        if (Test-PanelUp -Port $Port) {
            Add-Check -Name 'panel' -Status 'repaired' -Detail (($attempts -join '; ') + ' -> up after ' + ($attempt * 2) + ' s') -Seconds $watch.Elapsed.TotalSeconds
            return
        }
    }
    # last resort: the launcher the desk itself ships with
    $launcher = Join-Path $script:HubRoot '..\..\code\panel\launch_panel.ps1'
    try {
        if (Test-Path -LiteralPath $launcher) {
            $out = Join-Path $script:StateDir 'panel-call.log'
            $line = 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $launcher + '"'
            $null = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds 90
            $attempts += 'launch_panel.ps1 run'
        } else {
            $attempts += 'launch_panel.ps1 missing'
        }
    } catch { $attempts += ('launcher failed: ' + $_.Exception.Message) }
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        Start-Sleep -Seconds 2
        if (Test-PanelUp -Port $Port) {
            Add-Check -Name 'panel' -Status 'repaired' -Detail (($attempts -join '; ') + ' -> up') -Seconds $watch.Elapsed.TotalSeconds
            return
        }
    }
    Add-Check -Name 'panel' -Status 'broken' -Detail (('127.0.0.1:' + $Port + ' still closed | ') + ($attempts -join '; ')) -Seconds $watch.Elapsed.TotalSeconds
}

function Repair-MailboxLedger {
    # The worker report is the desk's own testimony.  state=error means the last
    # cycle threw; that is worth one line in the self-heal report, not a repair.
    param([string]$Repo)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $report = Read-JsonFile -Path (Join-Path (Join-Path (Join-Path $Repo 'results') 'status') 'hub_mailbox.json')
    if ($null -eq $report) {
        Add-Check -Name 'mailbox' -Status 'warn' -Detail 'no results/status/hub_mailbox.json on this branch' -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $state = [string](Get-Property $report 'state' '')
    $queued = [int](Get-Property $report 'queued' 0)
    if ($state -eq 'error') {
        Add-Check -Name 'mailbox' -Status 'broken' -Detail ('worker state=error, queued ' + $queued) -Seconds $watch.Elapsed.TotalSeconds
    } else {
        Add-Check -Name 'mailbox' -Status 'ok' -Detail ('worker state ' + $state + ', queued ' + $queued) -Seconds $watch.Elapsed.TotalSeconds
    }
}

function Get-MailboxAgeMinutes {
    param([string]$Repo)
    $paths = @((Join-Path $script:StateDir 'mailbox-last.json'),
               (Join-Path (Join-Path (Join-Path $Repo 'results') 'status') 'hub_mailbox.json'))
    $ages = @()
    foreach ($path in $paths) {
        try {
            $ledger = Read-JsonFile -Path $path
            $stamp = [string](Get-Property $ledger 'generated_at' '')
            $ledgerHost = [string](Get-Property $ledger 'host' '')
            if ($ledgerHost -and $ledgerHost -ne $env:COMPUTERNAME) { continue }
            if ($stamp) { $ages += ([datetimeoffset]::Now - [datetimeoffset]::Parse($stamp)).TotalMinutes }
        } catch { }
    }
    if ($ages.Count -gt 0) { return [double]($ages | Measure-Object -Minimum).Minimum }
    return -1.0
}

function Test-MailboxCommandLine {
    param([string]$CommandLine)
    if (-not $CommandLine -or $CommandLine -match '(?i)(?:^|\s)-(?:Command|EncodedCommand|Enc|c|e)(?:\s|=|$)') { return $false }
    return $CommandLine -match '(?i)(?:^|\s)-File(?:\s+|=)(?:\x22(?:[^\x22]*[\\/])?Invoke-CgmdMailbox\.ps1\x22|\x27(?:[^\x27]*[\\/])?Invoke-CgmdMailbox\.ps1\x27|(?:[^\x22\x27\s]*[\\/])?Invoke-CgmdMailbox\.ps1(?=\s|$))'
}

function Get-MailboxProcesses {
    param([int]$KnownPid = 0, [string]$KnownStarted = '')
    $rows = @()
    try {
        $rows = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
            $_.ProcessId -ne $PID -and $_.Name -in @('powershell.exe', 'pwsh.exe') -and
            (Test-MailboxCommandLine -CommandLine $_.CommandLine)
        })
    } catch {
        # A reused PID is not proof of a mailbox process.  Fall back only to
        # checking the exact command line via WMI on older Windows versions.
        try {
            $rows = @(Get-WmiObject Win32_Process -ErrorAction Stop | Where-Object {
                $_.ProcessId -ne $PID -and $_.Name -in @('powershell.exe', 'pwsh.exe') -and
                (Test-MailboxCommandLine -CommandLine $_.CommandLine)
            })
        } catch { }
    }
    if ($rows.Count -eq 0 -and $KnownPid -gt 0) {
        try {
            $row = Get-WmiObject Win32_Process -Filter ('ProcessId = {0}' -f $KnownPid) -ErrorAction Stop
            if ($row -and (Test-MailboxCommandLine -CommandLine $row.CommandLine)) { $rows = @($row) }
        } catch { }
    }
    $result = @()
    foreach ($row in $rows) {
        $created = $null
        try {
            if ($row.CreationDate -is [datetime]) { $created = $row.CreationDate }
            elseif ($row.CreationDate) { $created = [System.Management.ManagementDateTimeConverter]::ToDateTime([string]$row.CreationDate) }
        } catch { }
        if ($null -eq $created) {
            try { $created = (Get-Process -Id $row.ProcessId -ErrorAction Stop).StartTime } catch { }
        }
        if ($null -eq $created -and $KnownPid -eq $row.ProcessId -and $KnownStarted) {
            try { $created = [datetimeoffset]::Parse($KnownStarted).LocalDateTime } catch { }
        }
        $age = -1.0
        if ($null -ne $created) { $age = ((Get-Date) - $created).TotalMinutes }
        $command = ([string]$row.CommandLine) -replace 'https?://[^ ]+', '[url-redacted]'
        if ($command.Length -gt 300) { $command = $command.Substring(0, 300) }
        $result += [pscustomobject]@{
            pid = [int]$row.ProcessId; parent_pid = [int]$row.ParentProcessId; age_minutes = $age;
            created_at = $(if ($created) { $created.ToString('yyyy-MM-ddTHH:mm:sszzz') } else { '' }); command = $command
        }
    }
    return $result
}

function Test-MailboxProcessRunning {
    param([int]$KnownPid = 0)
    return (@(Get-MailboxProcesses -KnownPid $KnownPid).Count -gt 0)
}

function Publish-RecoveredMailbox {
    # The normal poll copies the ledger only when its signature changes.  If
    # that poll cannot start the worker, the watchdog must publish a successful
    # direct run itself.  Publish only once for a particular direct launch.
    param([string]$Repo, [string]$Branch, [string]$MarkerPath, $Marker)
    if (-not $Marker -or -not $Repo -or -not $Branch) { return $false }
    $started = [string](Get-Property $Marker 'started_at' '')
    $published = [string](Get-Property $Marker 'published_at' '')
    if (-not $started) { return $false }
    $local = Read-JsonFile -Path (Join-Path $script:StateDir 'mailbox-last.json')
    $generated = [string](Get-Property $local 'generated_at' '')
    if (-not $generated -or $generated -eq $published) { return $false }
    try {
        if ([datetimeoffset]::Parse($generated) -lt [datetimeoffset]::Parse($started)) { return $false }
    } catch { return $false }
    $target = Join-Path (Join-Path (Join-Path $Repo 'results') 'status') 'hub_mailbox.json'
    $previous = Read-JsonFile -Path $target
    try {
        if ([string](Get-Property $previous 'generated_at' '') -ne $generated) {
            Write-JsonFile -Path $target -Data $local
        }
        $null = Invoke-Git -Repo $Repo -GitArgs @('add', '--', 'results/status/hub_mailbox.json')
        $commit = Invoke-Git -Repo $Repo -GitArgs @('commit', '--only', '-m', 'mailbox: watchdog recovery report [desktop hub]', '--', 'results/status/hub_mailbox.json')
        if ($commit.Code -ne 0 -and $commit.Output -notmatch 'nothing to commit') { return $false }
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            $push = Invoke-Git -Repo $Repo -GitArgs @('push', 'origin', ('HEAD:' + $Branch))
            if ($push.Code -eq 0) {
                $Marker | Add-Member -MemberType NoteProperty -Name published_at -Value $generated -Force
                Write-JsonFile -Path $MarkerPath -Data $Marker
                return $true
            }
            $pull = Invoke-Git -Repo $Repo -GitArgs @('pull', '--rebase', '--autostash', 'origin', $Branch)
            if ($pull.Code -ne 0) { $null = Invoke-Git -Repo $Repo -GitArgs @('rebase', '--abort'); return $false }
        }
    } catch { Write-WatchLog ('could not publish direct mailbox report: ' + $_.Exception.Message) 'WARN' }
    return $false
}

function Repair-StalledMailbox {
    # Independent fallback: a poll task can be Ready while its cmd.exe child
    # returns a blank exit and never starts the worker.  Do not wait here; the
    # watchdog task must remain free to publish and to heal other components.
    param([string]$Repo, [string]$Branch, [string]$Ref = '', [int]$MaxJobs = 1,
          [string]$ConfigPath = '', [int]$StaleMinutes = 30, [int]$RetryMinutes = 15,
          [int]$ProcessStaleMinutes = 120)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $worker = Join-Path $PSScriptRoot 'Invoke-CgmdMailbox.ps1'
    if (-not (Test-Path -LiteralPath $worker)) {
        Add-Check -Name 'mailbox-recovery' -Status 'broken' -Detail 'Invoke-CgmdMailbox.ps1 missing' -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $age = Get-MailboxAgeMinutes -Repo $Repo
    $markerPath = Join-Path $script:StateDir 'mailbox-recovery.json'
    $marker = Read-JsonFile -Path $markerPath
    $published = Publish-RecoveredMailbox -Repo $Repo -Branch $Branch -MarkerPath $markerPath -Marker $marker
    if ($age -ge 0 -and $age -lt $StaleMinutes) {
        $detail = ('worker report age {0:N1} min' -f $age)
        if ($published) { $detail += '; direct report published' }
        Add-Check -Name 'mailbox-recovery' -Status 'ok' -Detail $detail -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $knownPid = [int](Get-Property $marker 'pid' 0)
    $knownStarted = [string](Get-Property $marker 'started_at' '')
    $running = @(Get-MailboxProcesses -KnownPid $knownPid -KnownStarted $knownStarted)
    if ($running.Count -eq 0 -and (Test-MailboxProcessRunning -KnownPid $knownPid)) {
        Add-Check -Name 'mailbox-recovery' -Status 'warn' -Detail 'mailbox process appeared during the scan; no duplicate launched' -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $killed = @()
    if ($running.Count -gt 0) {
        $fresh = @($running | Where-Object { $_.age_minutes -lt 0 -or $_.age_minutes -lt $ProcessStaleMinutes })
        $stale = @($running | Where-Object { $_.age_minutes -ge $ProcessStaleMinutes })
        foreach ($row in $stale) {
            try {
                & taskkill.exe /F /T /PID $row.pid 2>&1 | Out-Null
                Start-Sleep -Seconds 2
                if ($null -eq (Get-Process -Id $row.pid -ErrorAction SilentlyContinue)) {
                    $killed += ('pid {0} age {1:N1} min' -f $row.pid, $row.age_minutes)
                }
            } catch { }
        }
        if ($fresh.Count -gt 0) {
            $detail = @($fresh | ForEach-Object {
                'pid {0} parent {1} age {2:N1} min' -f $_.pid, $_.parent_pid, $_.age_minutes
            }) -join '; '
            if ($killed.Count -gt 0) { $detail += ('; stopped stale ' + ($killed -join ', ')) }
            Add-Check -Name 'mailbox-recovery' -Status 'warn' -Detail ('mailbox process already running: ' + $detail + '; no duplicate launched') -Seconds $watch.Elapsed.TotalSeconds
            return
        }
        if ($killed.Count -eq 0) {
            Add-Check -Name 'mailbox-recovery' -Status 'broken' -Detail ('stale mailbox process could not be stopped: ' + (($stale | ForEach-Object { [string]$_.pid }) -join ',')) -Seconds $watch.Elapsed.TotalSeconds
            return
        }
    }
    $lastAttempt = [string](Get-Property $marker 'started_at' '')
    if ($lastAttempt -and $killed.Count -eq 0) {
        try {
            $attemptAge = ([datetimeoffset]::Now - [datetimeoffset]::Parse($lastAttempt)).TotalMinutes
            if ($attemptAge -lt $RetryMinutes) {
                Add-Check -Name 'mailbox-recovery' -Status 'warn' -Detail ('last direct launch {0:N1} min ago; retry after {1} min' -f $attemptAge, $RetryMinutes) -Seconds $watch.Elapsed.TotalSeconds
                return
            }
        } catch { }
    }
    $exe = Join-Path $PSHOME 'powershell.exe'
    if (-not (Test-Path -LiteralPath $exe)) {
        $core = Join-Path $PSHOME 'pwsh.exe'
        if (Test-Path -LiteralPath $core) { $exe = $core } else { $exe = 'powershell.exe' }
    }
    $words = @('-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
               '-File', ('"{0}"' -f $worker), '-RepoPath', ('"{0}"' -f $Repo),
               '-MaxJobs', [string]$MaxJobs, '-Quiet')
    if ($Branch) { $words += @('-Branch', ('"{0}"' -f $Branch)) }
    if ($Ref) { $words += @('-Ref', ('"{0}"' -f $Ref)) }
    if ($ConfigPath) { $words += @('-ConfigPath', ('"{0}"' -f $ConfigPath)) }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $out = Join-Path $script:LogDir ('mailbox-recovery-{0}.out.log' -f $stamp)
    $err = Join-Path $script:LogDir ('mailbox-recovery-{0}.err.log' -f $stamp)
    try {
        $proc = Start-Process -FilePath $exe -ArgumentList ($words -join ' ') -WorkingDirectory $Repo `
            -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
        Write-JsonFile -Path $markerPath -Data ([ordered]@{
            pid = $proc.Id; started_at = Get-BeijingStamp; branch = $Branch; ref = $Ref;
            worker = $worker; stdout = $out; stderr = $err; previous_report_age_minutes = $age
        })
        $detail = ('started direct mailbox pid {0}; previous report age {1:N1} min' -f $proc.Id, $age)
        if ($killed.Count -gt 0) { $detail += ('; stopped stale ' + ($killed -join ', ')) }
        Add-Check -Name 'mailbox-recovery' -Status 'repaired' -Detail $detail -Seconds $watch.Elapsed.TotalSeconds
    } catch {
        Add-Check -Name 'mailbox-recovery' -Status 'broken' -Detail ('direct mailbox launch failed: ' + $_.Exception.Message) -Seconds $watch.Elapsed.TotalSeconds
    }
}

function Inspect-PollHealth {
    # Scheduled-task success and an old mailbox ledger are not proof of a live
    # worker. Publish a bounded, credential-redacted poll log tail on stale runs
    # so the next recovery action is evidence-based, not a blind task restart.
    param([string]$Repo)
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $age = Get-MailboxAgeMinutes -Repo $Repo
    if ($age -ge 0 -and $age -lt 75) {
        Add-Check -Name 'poll-diagnostics' -Status 'ok' -Detail ('worker report age {0:N1} min' -f $age) -Seconds $watch.Elapsed.TotalSeconds
        return
    }
    $logPath = Join-Path $script:LogDir ('hub-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))
    $tail = @()
    try {
        if (Test-Path -LiteralPath $logPath) {
            $tail = @(Get-Content -LiteralPath $logPath -Tail 10 -ErrorAction Stop | ForEach-Object {
                $line = [string]$_
                $line = $line -replace 'https?://[^ ]+', '[url-redacted]'
                if ($line.Length -gt 240) { $line = $line.Substring(0, 240) }
                $line
            })
        }
    } catch { $tail = @('poll log not readable') }
    $detail = ('worker report age {0:N1} min | ' -f $age) + ($tail -join ' | ')
    Add-Check -Name 'poll-diagnostics' -Status 'warn' -Detail $detail -Seconds $watch.Elapsed.TotalSeconds
}

# ---------------------------------------------------------------------------
# publishing
# ---------------------------------------------------------------------------
function Publish-SelfHeal {
    # One small file, only when it says something new.  The desk's own
    # Publish-Results does `add -A results/`, so anything left in the tree would
    # ride along with its next commit anyway - but a repair that is never
    # published is a repair nobody can see from a phone.
    param([string]$Repo, [string]$Branch, [string]$Trigger, [string]$Status, [int]$ThrottleMinutes = 10)
    if (-not $Repo -or -not (Test-Path -LiteralPath $Repo)) { return $false }
    $statusDir = Join-Path (Join-Path $Repo 'results') 'status'
    if (-not (Test-Path -LiteralPath $statusDir)) {
        New-Item -ItemType Directory -Path $statusDir -Force | Out-Null
    }
    $target = Join-Path $statusDir 'desk_selfheal.json'
    $head = (Invoke-Git -Repo $Repo -GitArgs @('rev-parse', '--short', 'HEAD')).Output
    $document = [ordered]@{
        schema       = 'cgmd.desk.selfheal.v1'
        generated_at = Get-BeijingStamp
        host         = $env:COMPUTERNAME
        branch       = $Branch
        head         = $head
        trigger      = $Trigger
        status       = $Status
        repaired     = @($script:Repaired)
        checks       = @($script:Checks)
    }
    $signature = ($document | ConvertTo-Json -Depth 8 -Compress)
    $previous = Read-JsonFile -Path $target
    # the signature travels inside the file: a reader on any branch can tell
    # "nothing changed" without re-running a single check
    if ($null -ne $previous) {
        $oldSignature = [string](Get-Property $previous 'signature' '')
        $oldAt = [string](Get-Property $previous 'generated_at' '')
        $age = -1.0
        if ($oldAt) {
            try { $age = ([datetimeoffset]::Now - [datetimeoffset]::Parse($oldAt)).TotalMinutes } catch { $age = -1.0 }
        }
        # not $quiet: PS variable names are case-insensitive, and $Quiet is this
        # script's [switch] parameter (the collision that once broke Test-CgmdHub).
        $unchanged = ($oldSignature -eq $signature) -and ($age -lt $ThrottleMinutes)
        if ($unchanged -and $Status -eq 'healthy') { return $false }
    }
    $document.Add('signature', $signature)
    try {
        Write-JsonFile -Path $target -Data $document
    } catch {
        Write-WatchLog ('could not write the self-heal report: ' + $_.Exception.Message) 'WARN'
        return $false
    }
    $null = Invoke-Git -Repo $Repo -GitArgs @('add', '--', 'results/status/desk_selfheal.json')
    $dirty = Invoke-Git -Repo $Repo -GitArgs @('status', '--porcelain', '--', 'results/status/desk_selfheal.json')
    if (-not $dirty.Output) { return $true }
    $commit = Invoke-Git -Repo $Repo -GitArgs @('commit', '-m', ('self-heal: ' + $Status + ' (' + ($script:Repaired -join ',') + ') [desktop hub]'))
    if ($commit.Code -ne 0 -and $commit.Output -notmatch 'nothing to commit') {
        Write-WatchLog ('self-heal commit failed: ' + $commit.Output) 'WARN'
        return $false
    }
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $push = Invoke-Git -Repo $Repo -GitArgs @('push', 'origin', ('HEAD:' + $Branch))
        if ($push.Code -eq 0) {
            Write-WatchLog ('published results/status/desk_selfheal.json to ' + $Branch)
            return $true
        }
        Write-WatchLog ('publish push failed (attempt ' + $attempt + '): ' + $push.Output) 'WARN'
        $pull = Invoke-Git -Repo $Repo -GitArgs @('pull', '--rebase', '--autostash', 'origin', $Branch)
        if ($pull.Code -ne 0) {
            $null = Invoke-Git -Repo $Repo -GitArgs @('rebase', '--abort')
            return $false
        }
    }
    return $false
}

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
$startedAt = Get-Date
$trigger = 'scheduled'
if ($FromPoll) { $trigger = 'poll' }
if ($HealRequestPath) { $trigger = 'heal-request' }
$lock = $null
$exitCode = 0
try {
    $lock = Open-WatchdogLock
    if ($null -eq $lock) {
        Write-WatchLog 'another watchdog is running, exiting' 'WARN'
        exit 0
    }

    $cfg = Get-HubConfig -Path $ConfigPath
    $repo = [string](Get-Property $cfg 'repo_path' '')
    $branch = [string](Get-Property $cfg 'branch' 'main')
    $script:Topic = [string](Get-Property $cfg 'ntfy_topic' 'arena-beacon-95bc796a66')
    $panelPort = [int](Get-Property $cfg 'panel_port' 18765)
    Write-WatchLog ('watchdog start trigger=' + $trigger + ' branch=' + $branch + ' force=' + [bool]$Force + ' fromPoll=' + [bool]$FromPoll)

    # 1. the poll task is the product; everything else is support
    Repair-PollTask
    # 2. the healer heals itself
    Repair-WatchdogTask
    # 3. a lock left behind by a killed poll blocks the next cycle
    Repair-PollLock
    # 4. the mailbox ledger is the desk's own testimony; when it is stale,
    # launch the worker independently instead of trusting the poll task state.
    if ($repo -and (Test-Path -LiteralPath $repo)) {
        Repair-MailboxLedger -Repo $repo
        Inspect-PollHealth -Repo $repo
        if ([bool](Get-Property $cfg 'mailbox_enabled' $true)) {
            Repair-StalledMailbox -Repo $repo -Branch $branch `
                -Ref ([string](Get-Property $cfg 'mailbox_ref' 'hub/mailbox')) `
                -MaxJobs ([int](Get-Property $cfg 'mailbox_jobs_per_poll' 1)) -ConfigPath $ConfigPath
        }
    }
    # 5. power and panel: the two things that make a healthy machine look dead
    if ($Force -or -not $FromPoll) { Repair-PowerPlan -ThrottleMinutes $PowerThrottleMinutes }
    if ($Force -or -not $FromPoll) { Repair-Panel -Port $panelPort }

    # 6. answer a heal request that arrived on the branch
    $request = $null
    if ($HealRequestPath -and (Test-Path -LiteralPath $HealRequestPath)) {
        $request = Read-JsonFile -Path $HealRequestPath
    }
    if ($null -ne $request) {
        $ackStatus = 'ok'
        $broken = @($script:Checks | Where-Object { $_.status -eq 'broken' })
        if ($broken.Count -gt 0) { $ackStatus = 'partial' }
        $summary = ('{0} check(s), {1} repaired, {2} still broken' -f
                    $script:Checks.Count, $script:Repaired.Count, $broken.Count)
        if (-not $AckPath) {
            $AckPath = Join-Path $repo 'results\status\desk_heal_ack.json'
        }
        Write-JsonFile -Path $AckPath -Data ([ordered]@{
            schema       = 'cgmd.desk.healack.v1'
            id           = [string](Get-Property $request 'id' '')
            request_schema = [string](Get-Property $request 'schema' '')
            healed_at    = Get-BeijingStamp
            host         = $env:COMPUTERNAME
            branch       = $branch
            head         = (Invoke-Git -Repo $repo -GitArgs @('rev-parse', '--short', 'HEAD')).Output
            status       = $ackStatus
            summary      = $summary
            trigger      = $trigger
            checks       = @($script:Checks)
        })
        try {
            Remove-Item -LiteralPath $HealRequestPath -Force -ErrorAction Stop
            Write-WatchLog ('heal request ' + (Get-Property $request 'id' '') + ' answered, request removed')
        } catch {
            Write-WatchLog ('could not remove the heal request: ' + $_.Exception.Message) 'WARN'
        }
        Send-Beacon -Title '[CGMD] self-heal request answered' -Message ($summary + ' | ' + ($script:Repaired -join ',')) -Tags @('white_check_mark')
    }

    # 7. state + report
    $brokenCount = @($script:Checks | Where-Object { $_.status -eq 'broken' }).Count
    $warnCount = @($script:Checks | Where-Object { $_.status -eq 'warn' }).Count
    $status = 'healthy'
    if ($script:Repaired.Count -gt 0) { $status = 'repaired' }
    if ($brokenCount -gt 0) { $status = 'broken' }
    elseif ($warnCount -gt 0 -and $status -eq 'healthy') { $status = 'warn' }

    Write-JsonFile -Path $script:StatePath -Data ([ordered]@{
        schema       = 'cgmd.desk.selfheal.state.v1'
        generated_at = Get-BeijingStamp
        host         = $env:COMPUTERNAME
        branch       = $branch
        trigger      = $trigger
        status       = $status
        repaired     = @($script:Repaired)
        checks       = @($script:Checks)
        seconds      = [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 1)
    })

    if ($repo -and (Test-Path -LiteralPath $repo)) {
        $published = Publish-SelfHeal -Repo $repo -Branch $branch -Trigger $trigger -Status $status -ThrottleMinutes $PublishThrottleMinutes
        if ($published -and ($status -eq 'repaired' -or $status -eq 'broken')) {
            Send-Beacon -Title ('[CGMD] self-heal: ' + $status) -Message ($script:Repaired.Count.ToString() + ' repaired: ' + ($script:Repaired -join ', ')) -Tags @('wrench')
        }
    }

    Write-WatchLog ('watchdog done: ' + $status + ' (' + $script:Checks.Count + ' checks, ' +
                    $script:Repaired.Count + ' repaired, ' + $brokenCount + ' broken, ' +
                    ([math]::Round(((Get-Date) - $startedAt).TotalSeconds, 1)).ToString() + ' s)')
    if ($brokenCount -gt 0) { $exitCode = 7 }
    elseif ($script:Repaired.Count -gt 0) { $exitCode = 6 }
    exit $exitCode
}
catch {
    Write-WatchLog ('watchdog error: ' + $_.Exception.Message + ' | ' + $_.ScriptStackTrace) 'ERROR'
    try {
        if ($repo) {
            Publish-SelfHeal -Repo $repo -Branch $branch -Trigger $trigger -Status 'error' -ThrottleMinutes 0 | Out-Null
        }
    } catch { }
    Send-Beacon -Title '[CGMD] watchdog error' -Message $_.Exception.Message -Tags @('rotating_light')
    exit 9
}
finally {
    if ($null -ne $lock) {
        try { $lock.Dispose() } catch { }
        try {
            if (Test-Path -LiteralPath $script:LockPath) { Remove-Item -LiteralPath $script:LockPath -Force }
        } catch { }
    }
}