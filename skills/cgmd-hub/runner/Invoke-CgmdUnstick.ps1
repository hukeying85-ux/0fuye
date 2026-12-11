<#
.SYNOPSIS
    One command to unstick this workstation's CGMD hub and show why it stalled.

.DESCRIPTION
    The poll runs one cycle at a time behind state\poll.lock.  When a cycle sleeps
    on a network call (a 3.6 GB peer repository, a stalled https transfer) the lock
    is held for up to 95 minutes and every queued job waits, while a lone task
    launch gives up immediately because the lock is taken.  Nothing off the machine
    can break that: jobs travel through the same poll.

    This script does what a human sitting at the desk would do:

      1. print the newest hub log tail (that is the evidence of WHY it stalled),
      2. kill poll/mailbox processes that have been running for too long,
      3. remove a lock whose holder is gone,
      4. run exactly one poll cycle in the foreground and report its exit code.

    It never edits code and never touches results - the poll itself does the
    fetch + reset to the branch tip.

.PARAMETER OlderThanMinutes
    Only kill a poll/mailbox process that has run at least this long.  A healthy
    cycle is seconds to a couple of minutes, so the default is safe.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File C:\cgmd\0fuye\skills\cgmd-hub\runner\Invoke-CgmdUnstick.ps1
#>
[CmdletBinding()]
param(
    [string]$ConfigPath,
    [int]$OlderThanMinutes = 8,
    [int]$LogLines = 40,
    [switch]$SkipPoll
)

$ErrorActionPreference = 'Continue'
$script:HubRoot = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $script:HubRoot 'state'
$logDir = Join-Path $script:HubRoot 'logs'

function Say($text, $colour = 'Gray') {
    Write-Host $text -ForegroundColor $colour
}

Say ('== CGMD unstick on {0} ({1}) ==' -f $env:COMPUTERNAME, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) 'Cyan'

# --- 1. why did it stall? ------------------------------------------------------
$today = Join-Path $logDir ('hub-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))
if (Test-Path -LiteralPath $today) {
    Say ('-- last {0} lines of {1} --' -f $LogLines, $today) 'Cyan'
    Get-Content -LiteralPath $today -Tail $LogLines | ForEach-Object { Say ('   ' + $_) }
} else {
    Say ('   (no hub log yet at {0})' -f $today) 'Yellow'
}

# --- 2. kill cycles that outstayed their welcome -------------------------------
$limit = (Get-Date).AddMinutes(-1 * [math]::Abs($OlderThanMinutes))
$victims = @()
try {
    $victims = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction Stop |
        Where-Object {
            $_.ProcessId -ne $PID -and
            $_.CreationDate -and
            $_.CreationDate -lt $limit -and
            $_.CommandLine -match 'Invoke-Cgmd(Poll|Mailbox|Watchdog)\.ps1'
        })
} catch {
    Say ('   could not enumerate processes: ' + $_.Exception.Message) 'Yellow'
}
if ($victims.Count -eq 0) {
    Say ('-- no poll/mailbox process older than {0} min --' -f $OlderThanMinutes) 'Green'
} else {
    foreach ($victim in $victims) {
        Say ('-- killing pid {0} (started {1}): {2}' -f $victim.ProcessId, $victim.CreationDate,
            ([string]$victim.CommandLine).Substring(0, [math]::Min(120, ([string]$victim.CommandLine).Length))) 'Yellow'
        try { & taskkill.exe /F /T /PID $victim.ProcessId 2>&1 | Out-Null } catch { }
    }
    Start-Sleep -Seconds 2
}

# --- 3. drop a lock whose holder is gone ---------------------------------------
$lock = Join-Path $stateDir 'poll.lock'
$pidFile = Join-Path $stateDir 'poll.pid'
if (Test-Path -LiteralPath $lock) {
    $holder = 0
    if (Test-Path -LiteralPath $pidFile) {
        try { $holder = [int]((Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json).pid) } catch { $holder = 0 }
    }
    $alive = ($holder -gt 0) -and ($null -ne (Get-Process -Id $holder -ErrorAction SilentlyContinue))
    if ($alive) {
        Say ('-- poll.lock still held by live pid {0}; leaving it alone --' -f $holder) 'Yellow'
    } else {
        Remove-Item -LiteralPath $lock -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        Say '-- removed poll.lock (holder was gone) --' 'Green'
    }
} else {
    Say '-- no poll.lock --' 'Green'
}

# --- 4. one foreground cycle ---------------------------------------------------
if ($SkipPoll) {
    Say '-- -SkipPoll: not running a cycle --' 'Gray'
    exit 0
}
$poll = Join-Path $PSScriptRoot 'Invoke-CgmdPoll.ps1'
if (-not (Test-Path -LiteralPath $poll)) {
    Say ('!! {0} is missing' -f $poll) 'Red'
    exit 4
}
Say '-- running one poll cycle (this is the step that answers the queue) --' 'Cyan'
$arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $poll, '-LogVerbose')
if ($ConfigPath) { $arguments += @('-ConfigPath', $ConfigPath) }
$watch = [Diagnostics.Stopwatch]::StartNew()
& powershell.exe @arguments
$code = $LASTEXITCODE
$watch.Stop()
Say ('-- poll exited {0} after {1:N0} s --' -f $code, $watch.Elapsed.TotalSeconds) ($(if ($code -eq 0) { 'Green' } else { 'Yellow' }))

$heartbeat = Join-Path $script:HubRoot 'state\hub-state.json'
if (Test-Path -LiteralPath $heartbeat) {
    try {
        $state = Get-Content -LiteralPath $heartbeat -Raw | ConvertFrom-Json
        Say ('-- heartbeat now: {0} state {1} head {2} poll #{3}' -f $state.at, $state.state,
            ([string]$state.head).Substring(0, [math]::Min(8, ([string]$state.head).Length)), $state.poll_count) 'Green'
    } catch { }
}
Say '-- done; send this output back --' 'Cyan'
exit $code
