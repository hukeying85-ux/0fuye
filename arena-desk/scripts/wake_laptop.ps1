#Requires -Version 5.1
<#
.SYNOPSIS
    One-command wake / re-link for the laptop side of the 0fuye git-mailbox loop.

.DESCRIPTION
    "wake the laptop again after a reboot or a dropped link" - after a reboot, a sleep, a VPN
    drop or a WLAN change, this script puts the machine back into the poll loop
    without anybody logging in and without a single pasted command.

    It does five things, each of them idempotent:

      1. probe      - is GitHub reachable, is the clone on the pinned branch,
                      is a worker already registered and running?
      2. repair     - fetch/reset to the pinned branch, then (re)register
                      CGMD-Hub-Poll (60 s) + CGMD-Hub-Watchdog (5 min) with
                      -RunWithoutLogon so they start at boot, not at logon.
      3. power      - AC: never sleep, lid close = do nothing (so a closed
                      laptop keeps polling).
      4. proof      - run tools/desk.py doctor and print the four ages; a saved
                      receipt id can be verified with -Job <id>.
      5. old desk   - -DisableOldAutostart removes the OLD ArenaDesk from every
                      autostart surface (HKCU/HKLM Run, Startup folders, and
                      the ArenaDesk logon scheduled task).  The new workbench
                      (arena-desk/workbench.py) is NOT registered for autostart
                      on purpose: it is started on demand.

    Nothing here deletes data.  `git reset --hard` is only reached with -Force
    or when the tree is clean; otherwise the script stops and says why.

.PARAMETER RepoPath
    Clone to repair (default C:\cgmd\0fuye, the path both machines already use).

.PARAMETER Branch
    Pinned worker branch (default arena/4dd6f102-0fuye - change only on handover).

.PARAMETER Status
    Read-only: probe + doctor, change nothing.

.PARAMETER Job
    After waking, verify one queued job id and print its receipt.

.PARAMETER DisableOldAutostart
    Turn off the previous Arena Desk's autostart entries (registry Run keys,
    Startup folders, ArenaDesk logon task).  Prints every surface it touched.

.PARAMETER NoPower
    Skip the power-plan changes.

.PARAMETER Force
    Allow `git reset --hard` even when the work tree is dirty (stashes first).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -Status

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -DisableOldAutostart
#>
[CmdletBinding()]
param(
    [string]$RepoPath = 'C:\cgmd\0fuye',
    [string]$Branch = 'arena/4dd6f102-0fuye',
    [string]$Job = '',
    [switch]$Status,
    [switch]$DisableOldAutostart,
    [switch]$NoPower,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$script:Problems = New-Object System.Collections.ArrayList
function Say([string]$Text, [string]$Level = 'INFO') {
    $stamp = (Get-Date).ToString('HH:mm:ss')
    Write-Host ("[{0}] {1,-5} {2}" -f $stamp, $Level, $Text)
    if ($Level -eq 'FAIL') { [void]$script:Problems.Add($Text) }
}
function Have([string]$Name) { return [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Get-PythonCommand {
    foreach ($cand in @(@('py', '-3'), @('python', ''), @('python3', ''))) {
        if (Have $cand[0]) { return , $cand }
    }
    return $null
}

function Invoke-GitSafe {
    param([string]$Dir, [string[]]$GitArgs)
    $saved = $env:GIT_TERMINAL_PROMPT
    $env:GIT_TERMINAL_PROMPT = '0'
    try {
        $out = & git -C $Dir @GitArgs 2>&1
        return [pscustomobject]@{ Code = $LASTEXITCODE; Text = ($out -join "`n") }
    } finally { $env:GIT_TERMINAL_PROMPT = $saved }
}

function Test-RegistryRunKey {
    param([string]$Path)
    $hits = @()
    if (-not (Test-Path -LiteralPath $Path)) { return $hits }
    $key = Get-Item -LiteralPath $Path -ErrorAction SilentlyContinue
    if ($null -eq $key) { return $hits }
    foreach ($name in @($key.GetValueNames())) {
        $value = [string]$key.GetValue($name)
        if ($value -match 'ArenaDesk|arena-desk|Arena Desk') {
            $hits += [pscustomobject]@{ Surface = $Path; Name = $name; Value = $value }
        }
    }
    return $hits
}

function Get-OldAutostart {
    $hits = @()
    foreach ($path in @(
            'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run',
            'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run',
            'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run')) {
        $hits += Test-RegistryRunKey -Path $path
    }
    foreach ($folder in @(
            (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'),
            (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs\Startup'))) {
        if (Test-Path -LiteralPath $folder) {
            foreach ($file in Get-ChildItem -LiteralPath $folder -File -ErrorAction SilentlyContinue) {
                if ($file.Name -match 'ArenaDesk|arena-desk|Arena Desk') {
                    $hits += [pscustomobject]@{ Surface = $folder; Name = $file.Name; Value = $file.FullName }
                }
            }
        }
    }
    $tasks = @()
    try { $tasks = @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskName -match 'ArenaDesk|Arena-Desk' }) } catch { }
    foreach ($t in $tasks) {
        $hits += [pscustomobject]@{ Surface = 'ScheduledTask'; Name = $t.TaskName; Value = [string]$t.State }
    }
    return $hits
}

function Disable-OldAutostart {
    $hits = @(Get-OldAutostart)
    if ($hits.Count -eq 0) {
        Say 'old Arena Desk autostart: none found (already off)' 'OK'
        return
    }
    foreach ($hit in $hits) {
        try {
            if ($hit.Surface -eq 'ScheduledTask') {
                Disable-ScheduledTask -TaskName $hit.Name -ErrorAction Stop | Out-Null
                Say ('disabled scheduled task ' + $hit.Name) 'OK'
            } elseif ($hit.Surface -like 'HKCU:*') {
                Remove-ItemProperty -LiteralPath $hit.Surface -Name $hit.Name -ErrorAction Stop
                Say ('removed HKCU Run value ' + $hit.Name) 'OK'
            } elseif ($hit.Surface -like 'HKLM:*') {
                try {
                    Remove-ItemProperty -LiteralPath $hit.Surface -Name $hit.Name -ErrorAction Stop
                    Say ('removed HKLM Run value ' + $hit.Name) 'OK'
                } catch {
                    Say ('needs an ADMIN shell to remove HKLM Run value ' + $hit.Name + ' - rerun elevated') 'WARN'
                }
            } else {
                $backup = Join-Path $env:TEMP ('arena-old-desk-' + $hit.Name)
                Move-Item -LiteralPath $hit.Value -Destination $backup -Force
                Say ('moved startup item ' + $hit.Name + ' -> ' + $backup) 'OK'
            }
        } catch {
            Say ('could not disable ' + $hit.Name + ': ' + $_.Exception.Message) 'WARN'
        }
    }
}

function Invoke-Probe {
    $python = Get-PythonCommand
    if ($null -eq $python) {
        Say 'no python on PATH (py -3 / python / python3 all missing)' 'FAIL'
    } else {
        $ver = & $python[0] @($python[1..($python.Count - 1)] | Where-Object { $_ }) -c "import sys;print(sys.version.split()[0])" 2>&1
        Say ('python ' + ($ver -join ' ').Trim()) 'OK'
    }

    # GitHub reachability: the poll loop is dead without it, and a captive
    # portal / half-dead VPN state looks exactly like "the desk is asleep".
    $reachable = $false
    try {
        $req = [System.Net.WebRequest]::Create('https://github.com/')
        $req.Timeout = 8000
        $req.Method = 'HEAD'
        $resp = $req.GetResponse()
        $reachable = ([int]$resp.StatusCode -ge 200)
        $resp.Close()
    } catch { $reachable = $false }
    if ($reachable) { Say 'github.com reachable' 'OK' } else { Say 'github.com NOT reachable (VPN / proxy / DNS?)' 'FAIL' }

    if (-not (Test-Path -LiteralPath (Join-Path $RepoPath '.git'))) {
        Say ('no clone at ' + $RepoPath + ' - see INSTALL-zh.md (one-time clone)') 'FAIL'
        return $false
    }
    $head = Invoke-GitSafe -Dir $RepoPath -GitArgs @('rev-parse', '--abbrev-ref', 'HEAD')
    Say ('clone ' + $RepoPath + ' on ' + $head.Text.Trim()) 'OK'

    foreach ($task in @('CGMD-Hub-Poll', 'CGMD-Hub-Watchdog')) {
        $t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        if ($null -eq $t) { Say ('scheduled task ' + $task + ' MISSING') 'FAIL'; continue }
        $info = Get-ScheduledTaskInfo -TaskName $task
        Say ('task ' + $task + ' state=' + $t.State + ' last=' + $info.LastRunTime + ' next=' + $info.NextRunTime) 'OK'
    }
    return $true
}

function Invoke-Repair {
    param([bool]$RepoOk)
    if (-not $RepoOk) { return }

    $dirty = (Invoke-GitSafe -Dir $RepoPath -GitArgs @('status', '--porcelain')).Text.Trim()
    if ($dirty -and -not $Force) {
        Say 'work tree is dirty - not touching it. Re-run with -Force (stashes first) to self-heal.' 'WARN'
    } else {
        if ($dirty) {
            $stash = Invoke-GitSafe -Dir $RepoPath -GitArgs @('stash', 'push', '-u', '-m', ('wake_laptop ' + (Get-Date).ToString('s')))
            Say ('stashed local changes: ' + $stash.Text.Trim()) 'WARN'
        }
        $fetch = Invoke-GitSafe -Dir $RepoPath -GitArgs @('fetch', '--quiet', 'origin', ('+' + $Branch + ':refs/remotes/origin/' + $Branch))
        if ($fetch.Code -ne 0) {
            Say ('git fetch failed: ' + $fetch.Text.Trim()) 'FAIL'
        } else {
            $checkout = Invoke-GitSafe -Dir $RepoPath -GitArgs @('checkout', '--force', '-B', $Branch, ('origin/' + $Branch))
            if ($checkout.Code -ne 0) { Say ('git checkout failed: ' + $checkout.Text.Trim()) 'FAIL' }
            else { Say ('clone reset to ' + $Branch) 'OK' }
        }
    }

    $register = Join-Path $RepoPath 'skills\cgmd-hub\runner\Register-CgmdHubTask.ps1'
    if (-not (Test-Path -LiteralPath $register)) {
        Say ('worker registrar missing: ' + $register) 'FAIL'
    } else {
        # -RunWithoutLogon is the whole point: S4U + AtStartup means the poll
        # starts at boot even when nobody is logged in (login-screen stall was
        # the 2026-12-07 outage).  Register-CgmdHubTask is idempotent.
        $regArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $register, '-RunWithoutLogon', '-SkipFirstRun')
        $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList $regArgs -Wait -PassThru -WindowStyle Hidden
        if ($proc.ExitCode -eq 0) { Say 'CGMD-Hub-Poll re-registered (S4U, at startup)' 'OK' }
        else { Say ('Register-CgmdHubTask exit ' + $proc.ExitCode + ' - usually needs an ADMIN shell') 'WARN' }

        $wd = Join-Path $RepoPath 'skills\cgmd-hub\runner\Register-CgmdWatchdogTask.ps1'
        if (Test-Path -LiteralPath $wd) {
            $proc2 = Start-Process -FilePath 'powershell.exe' -Wait -PassThru -WindowStyle Hidden `
                -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $wd)
            if ($proc2.ExitCode -eq 0) { Say 'CGMD-Hub-Watchdog re-registered' 'OK' }
            else { Say ('Register-CgmdWatchdogTask exit ' + $proc2.ExitCode) 'WARN' }
        }
    }

    # Kick one poll now instead of waiting up to 60 s.
    $poll = Join-Path $RepoPath 'skills\cgmd-hub\runner\Invoke-CgmdPoll.ps1'
    if (Test-Path -LiteralPath $poll) {
        try {
            Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ArgumentList @(
                '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $poll, '-MaxRunMinutes', '5') | Out-Null
            Say 'kicked one poll cycle' 'OK'
        } catch { Say ('could not kick a poll: ' + $_.Exception.Message) 'WARN' }
    }
}

function Set-PowerForPolling {
    try {
        powercfg /change standby-timeout-ac 0 | Out-Null
        powercfg /change hibernate-timeout-ac 0 | Out-Null
        powercfg /change monitor-timeout-ac 15 | Out-Null
        powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0 | Out-Null
        powercfg /setactive SCHEME_CURRENT | Out-Null
        Say 'power: AC never sleeps, lid close does nothing' 'OK'
    } catch { Say ('power plan: ' + $_.Exception.Message) 'WARN' }
}

function Show-Doctor {
    $python = Get-PythonCommand
    if ($null -eq $python) { return }
    $desk = Join-Path $RepoPath 'tools\desk.py'
    if (-not (Test-Path -LiteralPath $desk)) { Say ('tools/desk.py missing in ' + $RepoPath) 'FAIL'; return }
    $pre = @()
    if ($python.Count -gt 1) { $pre = @($python[1..($python.Count - 1)] | Where-Object { $_ }) }
    $out = & $python[0] @pre $desk doctor 2>&1
    $text = ($out -join "`n")
    if ($text -match '"alive":\s*true') { Say 'desk is ALIVE' 'OK' } else { Say 'desk reports alive:false (queued jobs keep waiting, see docs/DESK-WAKE-zh.md)' 'WARN' }
    try {
        $json = ($text.Substring($text.IndexOf('{'))) | ConvertFrom-Json
        Say ('desk=' + $json.desk + ' branch=' + $json.desk_branch + ' heartbeat=' + $json.heartbeat_age_minutes + 'm worker=' + $json.worker_report_age_minutes + 'm') 'INFO'
    } catch { }
    if ($Job) {
        $receipt = & $python[0] @pre $desk show $Job 2>&1
        Say ('receipt ' + $Job + ': ' + (($receipt -join ' ').Trim())) 'INFO'
    }
}

# ---------------------------------------------------------------- main ------
Say 'arena-desk wake: ' + $RepoPath
$repoOk = Invoke-Probe
if ($DisableOldAutostart) { Disable-OldAutostart }
if (-not $Status) {
    Invoke-Repair -RepoOk $repoOk
    if (-not $NoPower) { Set-PowerForPolling }
}
Show-Doctor

if ($Status) { Say 'read-only run (-Status): nothing changed' 'INFO' }
if ($script:Problems.Count -gt 0) {
    Say ('done with ' + $script:Problems.Count + ' problem(s)') 'FAIL'
    exit 1
}
Say 'done: machine is in the poll loop' 'OK'
exit 0
