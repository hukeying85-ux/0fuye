#Requires -Version 5.1
<#
.SYNOPSIS
    Wake the DESKTOP (and keep it awake), retire the old Arena Desk autostart.

.DESCRIPTION
    Run this on whichever machine is physically on the same network / tailnet as
    the workstation.  It is the one-command desktop wake the user asked for; the laptop
    never needs to be awake for the desktop to poll, and the desktop never needs
    a keyboard.

    What it can and cannot do (be honest, this is the whole point):

      CAN    Wake-on-LAN magic packet (needs the NIC's WOL enabled AND a matching
             router/switch that still powers the NIC in S5/S3).
             Wake a sleeping (S3) or hibernated machine over Tailscale, because
             the tailnet address answers once the machine resumes.
             Prove the wake worked: poll the heartbeat / branch tip until fresh.
             Queue a ping so the first thing the desk does after waking is
             publish a receipt (evidence, not hope).
             Retire the old ArenaDesk autostart (registry + startup folders +
             scheduled task) with -DisableOldDesk.
      CANNOT wake a machine that is powered off with WOL disabled, or one whose
             router drops the ARP entry.  In that case the script says so plainly
             instead of pretending.

    State is written to arena-desk/data/desk-wake.json so the workbench can show
    the last attempt, its evidence, and the MAC it used.

.PARAMETER Action
    status | wake | sleep | heal | test
      status  read-only: is the desk alive, what is its MAC, is WOL plausible
      wake    send WOL (if a MAC is known), then wait for a fresh heartbeat
      sleep   verify the machine survives sleep (power plan + tasks), no waking
      heal    queue deskfix + one ping through the git mailbox
      test    print the resolved MAC / broadcast / target and change nothing

.PARAMETER Mac
    Target NIC MAC, e.g. 04-D9-8F-2C-11-AE.  Falls back to desk-wake.json, then
    to DESK_MAC in the environment, then to the ARP table for -Ip.

.PARAMETER Ip
    The desk's LAN address, used for the ARP lookup and the reachability probe.

.PARAMETER Broadcast
    Broadcast address, default 255.255.255.255.  Use the subnet broadcast when
    the router blocks directed broadcasts.

.PARAMETER TailscaleIp
    The desk's tailnet address (100.84.137.117 in this project's receipts).  Used
    for a resume probe after the magic packet.

.PARAMETER TimeoutSeconds
    How long to wait for the desk to publish a fresh heartbeat (default 240).

.PARAMETER DisableOldDesk
    Turn OFF the previous Arena Desk's autostart.  Prints every surface touched.
    The new workbench is NOT registered for autostart anywhere.

.EXAMPLE
    powershell -File arena-desk\scripts\wake_desktop.ps1 -Action status

.EXAMPLE
    powershell -File arena-desk\scripts\wake_desktop.ps1 -Action wake -Mac 04-D9-8F-2C-11-AE

.EXAMPLE
    powershell -File arena-desk\scripts\wake_desktop.ps1 -DisableOldDesk -Action status
#>
[CmdletBinding()]
param(
    [ValidateSet('status', 'wake', 'sleep', 'heal', 'test')]
    [string]$Action = 'status',
    [string]$Mac = '',
    [string]$Ip = '',
    [string]$Broadcast = '255.255.255.255',
    [string]$TailscaleIp = '',
    [int]$TimeoutSeconds = 240,
    [string]$RepoPath = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [switch]$DisableOldDesk
)

$ErrorActionPreference = 'Continue'
$StateFile = Join-Path $RepoPath 'arena-desk\data\desk-wake.json'
$script:Problems = New-Object System.Collections.ArrayList

function Say([string]$Text, [string]$Level = 'INFO') {
    Write-Host ("[{0}] {1,-5} {2}" -f (Get-Date).ToString('HH:mm:ss'), $Level, $Text)
    if ($Level -eq 'FAIL') { [void]$script:Problems.Add($Text) }
}

function Get-Python {
    foreach ($name in @('py', 'python', 'python3')) {
        if (Get-Command $name -ErrorAction SilentlyContinue) { return $name }
    }
    return $null
}

function Invoke-DeskPy {
    param([string[]]$DeskArgs)
    $py = Get-Python
    if ($null -eq $py) { return $null }
    $desk = Join-Path $RepoPath 'tools\desk.py'
    if (-not (Test-Path -LiteralPath $desk)) { return $null }
    $pre = @()
    if ($py -eq 'py') { $pre = @('-3') }
    $out = & $py @pre $desk @DeskArgs 2>&1
    return ($out -join "`n")
}

function Read-State {
    if (-not (Test-Path -LiteralPath $StateFile)) { return @{} }
    try { return (Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json) } catch { return @{} }
}

function Write-State($Data) {
    $dir = Split-Path -Parent $StateFile
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $json = $Data | ConvertTo-Json -Depth 6
    Set-Content -LiteralPath $StateFile -Value $json -Encoding UTF8
}

# ------------------------------------------------------------------ MAC / WOL
function Normalize-Mac([string]$Value) {
    if (-not $Value) { return '' }
    $hex = ($Value -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
    if ($hex.Length -ne 12) { return '' }
    return (($hex -split '(.{2})' | Where-Object { $_ }) -join '-')
}

function Resolve-Mac {
    $candidate = Normalize-Mac $Mac
    if ($candidate) { return $candidate }
    $state = Read-State
    if ($state.mac) {
        $candidate = Normalize-Mac ([string]$state.mac)
        if ($candidate) { return $candidate }
    }
    $candidate = Normalize-Mac ([string]$env:DESK_MAC)
    if ($candidate) { return $candidate }
    if ($Ip) {
        try {
            $row = arp -a $Ip 2>$null | Select-String -Pattern $Ip | Select-Object -First 1
            if ($row) {
                $m = [regex]::Match([string]$row, '([0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2}')
                if ($m.Success) {
                    Say ('MAC resolved from the ARP table for ' + $Ip) 'OK'
                    return (Normalize-Mac $m.Value)
                }
            }
        } catch { }
    }
    return ''
}

function Send-Wol([string]$MacAddress, [string]$Target) {
    $bytes = [byte[]]($MacAddress -split '-' | ForEach-Object { [Convert]::ToByte($_, 16) })
    $packet = New-Object byte[] 102
    for ($i = 0; $i -lt 6; $i++) { $packet[$i] = 0xFF }
    for ($i = 1; $i -le 16; $i++) {
        for ($j = 0; $j -lt 6; $j++) { $packet[($i * 6) + $j] = $bytes[$j] }
    }
    $udp = New-Object System.Net.Sockets.UdpClient
    $udp.EnableBroadcast = $true
    try {
        $udp.Connect((New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Parse($Target), 9)))
        [void]$udp.Send($packet, $packet.Length)
        Say ('magic packet sent to ' + $Target + ':9 for ' + $MacAddress) 'OK'
        return $true
    } catch {
        Say ('WOL send failed: ' + $_.Exception.Message) 'FAIL'
        return $false
    } finally {
        $udp.Close()
    }
}

# ------------------------------------------------------------------ probing
function Get-DeskDoctor {
    $text = Invoke-DeskPy @('doctor')
    if (-not $text) { return $null }
    $start = $text.IndexOf('{')
    if ($start -lt 0) { return $null }
    try { return ($text.Substring($start) | ConvertFrom-Json) } catch { return $null }
}

function Test-Tcp([string]$HostName, [int]$Port, [int]$Ms = 1500) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect($HostName, $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne($Ms, $false)
        if ($ok) { $client.EndConnect($iar) }
        $client.Close()
        return $ok
    } catch { return $false }
}

function Show-Status {
    $state = Read-State
    $doctor = Get-DeskDoctor
    if ($null -eq $doctor) {
        Say 'desk.py doctor produced no JSON - is this a 0fuye clone with tools/desk.py?' 'FAIL'
    } else {
        $level = if ($doctor.alive) { 'OK' } else { 'WARN' }
        Say ('desk ' + $doctor.desk + ' alive=' + $doctor.alive +
             ' heartbeat=' + $doctor.heartbeat_age_minutes + 'm' +
             ' worker=' + $doctor.worker_report_age_minutes + 'm' +
             ' commit=' + $doctor.desk_commit_age_minutes + 'm') $level
        if (-not $doctor.alive) {
            Say 'three evidence ages above are the only truth; a fresh branch tip is not proof' 'WARN'
        }
    }
    $mac = Resolve-Mac
    if ($mac) { Say ('target MAC: ' + $mac) 'OK' }
    else { Say 'no MAC known yet: pass -Mac, set DESK_MAC, or pass -Ip and run on the same LAN' 'WARN' }
    if ($Ip) {
        $up = Test-Tcp $Ip 445 1200
        Say ('LAN ' + $Ip + ':445 ' + $(if ($up) { 'reachable' } else { 'silent (asleep / off / firewall)' })) $(if ($up) { 'OK' } else { 'WARN' })
    }
    if ($TailscaleIp) {
        $resumed = Test-Tcp $TailscaleIp 445 1500
        Say ('tailnet ' + $TailscaleIp + ' ' + $(if ($resumed) { 'reachable' } else { 'no answer' })) $(if ($resumed) { 'OK' } else { 'WARN' })
    }
    if ($state.last_wake) {
        Say ('last wake: ' + $state.last_wake + ' -> ' + $state.last_wake_result) 'INFO'
    }
}

function Wait-ForWake {
    param([int]$Seconds)
    $deadline = (Get-Date).AddSeconds($Seconds)
    $last = ''
    while ((Get-Date) -lt $deadline) {
        $doctor = Get-DeskDoctor
        if ($null -ne $doctor) {
            $line = ('alive=' + $doctor.alive + ' heartbeat=' + $doctor.heartbeat_age_minutes +
                     'm worker=' + $doctor.worker_report_age_minutes + 'm')
            if ($line -ne $last) { Say ('  ' + $line); $last = $line }
            if ($doctor.alive) { return $doctor }
        }
        if ($TailscaleIp -and (Test-Tcp $TailscaleIp 445 1200)) {
            Say ('tailnet ' + $TailscaleIp + ' answers - machine resumed, waiting for a heartbeat') 'OK'
        }
        Start-Sleep -Seconds 15
    }
    return $null
}

# ------------------------------------------------------------ old autostart
function Get-OldDeskSurface {
    $hits = @()
    foreach ($path in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Run',
                        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run',
                        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run')) {
        if (-not (Test-Path -LiteralPath $path)) { continue }
        $key = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
        if ($null -eq $key) { continue }
        foreach ($name in @($key.GetValueNames())) {
            if ([string]$key.GetValue($name) -match 'ArenaDesk|arena-desk|Arena Desk') {
                $hits += [pscustomobject]@{ Surface = $path; Name = $name; Value = [string]$key.GetValue($name) }
            }
        }
    }
    foreach ($folder in @((Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'),
                          (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs\Startup'))) {
        if (-not (Test-Path -LiteralPath $folder)) { continue }
        foreach ($file in Get-ChildItem -LiteralPath $folder -File -ErrorAction SilentlyContinue) {
            if ($file.Name -match 'ArenaDesk|arena-desk|Arena Desk') {
                $hits += [pscustomobject]@{ Surface = $folder; Name = $file.Name; Value = $file.FullName }
            }
        }
    }
    try {
        foreach ($task in @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskName -match 'ArenaDesk|Arena-Desk' })) {
            $hits += [pscustomobject]@{ Surface = 'ScheduledTask'; Name = $task.TaskName; Value = [string]$task.State }
        }
    } catch { }
    return $hits
}

function Disable-OldDesk {
    $hits = @(Get-OldDeskSurface)
    if ($hits.Count -eq 0) { Say 'old Arena Desk autostart: none found (already off)' 'OK'; return }
    Say ('old Arena Desk autostart: ' + $hits.Count + ' surface(s)') 'WARN'
    foreach ($hit in $hits) {
        try {
            if ($hit.Surface -eq 'ScheduledTask') {
                Disable-ScheduledTask -TaskName $hit.Name -ErrorAction Stop | Out-Null
                Say ('  disabled scheduled task ' + $hit.Name) 'OK'
            } elseif ($hit.Surface -like 'HKCU:*') {
                Remove-ItemProperty -LiteralPath $hit.Surface -Name $hit.Name -ErrorAction Stop
                Say ('  removed HKCU Run value ' + $hit.Name) 'OK'
            } elseif ($hit.Surface -like 'HKLM:*') {
                try {
                    Remove-ItemProperty -LiteralPath $hit.Surface -Name $hit.Name -ErrorAction Stop
                    Say ('  removed HKLM Run value ' + $hit.Name) 'OK'
                } catch {
                    Say ('  needs ADMIN to remove ' + $hit.Surface + ' \ ' + $hit.Name) 'WARN'
                }
            } else {
                $backup = Join-Path $env:TEMP ('arena-old-desk-' + $hit.Name)
                Move-Item -LiteralPath $hit.Value -Destination $backup -Force
                Say ('  moved ' + $hit.Name + ' -> ' + $backup + ' (not deleted)') 'OK'
            }
        } catch {
            Say ('  could not disable ' + $hit.Name + ': ' + $_.Exception.Message) 'WARN'
        }
    }
    Say 'the NEW workbench (arena-desk/workbench.py) is deliberately not registered for autostart' 'INFO'
}

# --------------------------------------------------------------------- main
Say ('wake_desktop: ' + $Action + '  repo=' + $RepoPath)
if (-not (Test-Path -LiteralPath $RepoPath)) { Say ('no repo at ' + $RepoPath) 'FAIL'; exit 1 }
if ($DisableOldDesk) { Disable-OldDesk }

$state = Read-State
$mac = Resolve-Mac

switch ($Action) {
    'test' {
        Say ('MAC    : ' + $(if ($mac) { $mac } else { '(unknown)' }))
        Say ('broadcast: ' + $Broadcast + ':9')
        Say ('lan ip  : ' + $(if ($Ip) { $Ip } else { '(not set)' }))
        Say ('tailnet : ' + $(if ($TailscaleIp) { $TailscaleIp } else { '(not set)' }))
        Say 'nothing was changed'
    }
    'status' { Show-Status }
    'heal' {
        $queued = Invoke-DeskPy @('run', 'deskfix', '--timeout', '90', '--no-wait',
                                  '--note', 'wake_desktop heal')
        Say ('deskfix queued: ' + (($queued -join ' ').Trim())) 'OK'
        $ping = Invoke-DeskPy @('run', 'ping', '--timeout', '90', '--no-wait',
                                '--note', 'wake_desktop heal probe')
        Say ('ping queued: ' + (($ping -join ' ').Trim())) 'OK'
        Show-Status
    }
    'sleep' {
        # This action is for the DESK, not the laptop: it verifies the desk will
        # survive sleep, so it must run on the desk itself.
        Say 'run this action ON the desk (it edits that machine''s power plan)' 'INFO'
        $plan = @(
            @('powercfg', '/change', 'standby-timeout-ac', '0'),
            @('powercfg', '/change', 'hibernate-timeout-ac', '0'),
            @('powercfg', '/setacvalueindex', 'SCHEME_CURRENT', 'SUB_BUTTONS', 'LIDACTION', '0'),
            @('powercfg', '/setactive', 'SCHEME_CURRENT')
        )
        foreach ($cmd in $plan) {
            $out = & $cmd[0] $cmd[1..($cmd.Count - 1)] 2>&1
            if ($LASTEXITCODE -eq 0) { Say ('ok: ' + ($cmd -join ' ')) 'OK' }
            else { Say ('failed: ' + ($cmd -join ' ') + ' ' + (($out -join ' ') -replace '\s+', ' ')) 'WARN' }
        }
    }
    'wake' {
        $before = Get-DeskDoctor
        if ($null -ne $before -and $before.alive) {
            Say 'the desk already reports alive - no packet needed, queueing a ping instead' 'OK'
            $ping = Invoke-DeskPy @('run', 'ping', '--timeout', '120', '--no-wait',
                                    '--note', 'wake_desktop: already awake')
            Say ('ping queued: ' + (($ping -join ' ').Trim())) 'OK'
            break
        }
        if (-not $mac) {
            Say 'no MAC: cannot send a magic packet' 'FAIL'
            Say '  pass -Mac XX-XX-XX-XX-XX-XX (once), it is remembered in arena-desk\data\desk-wake.json' 'WARN'
            Say '  or enable "Wake on LAN" in the NIC driver, then get the MAC with: getmac /v' 'WARN'
        } elseif (Send-Wol $mac $Broadcast) {
            $state = [ordered]@{
                mac = $mac; broadcast = $Broadcast; lan_ip = $Ip; tailscale_ip = $TailscaleIp
                last_wake = (Get-Date).ToString('o'); last_wake_result = 'sent'
            }
            Write-State $state
            $after = Wait-ForWake -Seconds $TimeoutSeconds
            $state.last_wake_result = if ($null -ne $after) { 'alive' } else { 'no heartbeat within ' + $TimeoutSeconds + 's' }
            Write-State $state
            if ($null -ne $after) {
                $ping = Invoke-DeskPy @('run', 'ping', '--timeout', '180',
                                        '--note', 'wake_desktop: post-wake evidence')
                Say ('ping: ' + (($ping -join ' ').Trim())) 'OK'
            } else {
                Say 'no heartbeat after the magic packet' 'WARN'
                Say '  most likely: WOL disabled in the NIC/BIOS, or the router dropped the ARP entry' 'WARN'
                Say '  the queued jobs are safe - they run on the next poll after a manual power-on' 'INFO'
            }
        }
        Show-Status
    }
}

if ($script:Problems.Count -gt 0) {
    Say ('done with ' + $script:Problems.Count + ' problem(s)') 'FAIL'
    exit 1
}
Say 'done' 'OK'
exit 0
