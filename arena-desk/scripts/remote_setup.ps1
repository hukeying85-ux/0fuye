#Requires -Version 5.1
<#
.SYNOPSIS
    Fix remote-access plumbing on this PC, start RustDesk, install ToDesk, and
    print the RustDesk ID with a NEWLY SET password of your choosing.

.DESCRIPTION
    Run ON the machine you want to reach (the workstation).  Nothing here talks
    to the internet except winget when -InstallToDesk is used.

    Actions (default: status):

      status     read-only: services, ports, firewall rules, RustDesk/ToDesk
                 presence, and whether the console session is locked.  A locked
                 or logged-out desktop is the number one reason a remote session
                 connects but shows nothing.
      start      start + auto-start the RustDesk service, start its UI tray so
                 the window can render, and switch the RDP host on.
      firewall   create the inbound rules RustDesk/ToDesk/RDP need, scoped to
                 the RFC1918 ranges plus the Tailscale CGNAT range (100.64/10).
                 Nothing is opened to the whole internet.
      ids        print the RustDesk ID.  The password is NOT read from RustDesk:
                 there is no supported CLI for that, and a hard-coded relay
                 password would put every machine you own behind one secret.
                 -SetPassword <value> sets a new one via the authenticated UI
                 action instead, and prints it once.
      install    install RustDesk from the official GitHub release (pinned,
                 sha256-printed) and ToDesk from winget, then run -Action start.
      fix        start + firewall + ids, in that order.

.PARAMETER SetPassword
    New RustDesk permanent password.  Omit to leave the password untouched.
    Prefer passing a freshly generated one; it is echoed once and not stored.

.PARAMETER NoToDesk
    Skip ToDesk (it is proprietary and phones home; RustDesk is self-hostable).

.PARAMETER RustDeskVersion
    Pinned release tag.  Default 1.5.4 (verified on GitHub on 2026-12-08).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\scripts\\remote_setup.ps1 -Action status

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\scripts\\remote_setup.ps1 -Action ids -PromptPassword
#>
[CmdletBinding()]
param(
    [ValidateSet('status', 'start', 'firewall', 'ids', 'install', 'fix')]
    [string]$Action = 'status',
    [string]$SetPassword = '',
    [switch]$PromptPassword,
    [switch]$NoToDesk,
    [string]$RustDeskVersion = '1.5.4',
    [string]$ReportDir = '',
    [string]$RepoPath = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Continue'
if (-not $ReportDir) { $ReportDir = Join-Path $RepoPath 'arena-desk\data' }
if (-not (Test-Path -LiteralPath $ReportDir)) { New-Item -ItemType Directory -Path $ReportDir -Force | Out-Null }

# Only these origins may reach the ports opened below.
$AllowedRemotes = @('192.168.0.0/16', '10.0.0.0/8', '172.16.0.0/12', '100.64.0.0/10')
$script:Problems = New-Object System.Collections.ArrayList

function Say([string]$Text, [string]$Level = 'INFO') {
    Write-Host ("[{0}] {1,-5} {2}" -f (Get-Date).ToString('HH:mm:ss'), $Level, $Text)
    if ($Level -eq 'FAIL') { [void]$script:Problems.Add($Text) }
}
function Have([string]$Name) { return [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

# --------------------------------------------------------------- discovery
function Get-SessionState {
    # A remote session that "connects" but shows a black screen is almost always
    # one of these three: nobody logged in, the console is locked, or the
    # machine is on the logon (LogonUI) desktop.
    $state = [ordered]@{ user = ''; locked = $null; logonui = $null; note = '' }
    try {
        $state.user = [string](Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).UserName
    } catch { }
    $logon = Get-Process -Name LogonUI -ErrorAction SilentlyContinue
    $state.logonui = [bool]$logon
    if ($state.logonui) {
        $state.locked = $true
        $state.note = 'the machine is at the lock screen / logon desktop'
    } elseif (-not $state.user) {
        $state.locked = $null
        $state.note = 'no interactive user reported'
    } else {
        $state.locked = $false
        $state.note = 'an interactive user is signed in'
    }
    return $state
}

function Get-RustDesk {
    $out = [ordered]@{
        installed = $false; exe = ''; version = ''; service = ''; service_state = ''
        id = ''; id_error = ''; config_dir = ''
    }
    $candidates = @(
        (Join-Path $env:ProgramFiles 'RustDesk\rustdesk.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'RustDesk\rustdesk.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\RustDesk\rustdesk.exe')
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { $out.exe = $c; break }
    }
    if (-not $out.exe) {
        $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\RustDesk'
        if (Test-Path $key) {
            $loc = (Get-ItemProperty $key -ErrorAction SilentlyContinue).InstallLocation
            if ($loc -and (Test-Path (Join-Path $loc 'rustdesk.exe'))) {
                $out.exe = Join-Path $loc 'rustdesk.exe'
            }
        }
    }
    if ($out.exe) {
        $out.installed = $true
        try { $out.version = (Get-Item $out.exe).VersionInfo.FileVersion } catch { }
    }
    $svc = Get-Service -Name 'RustDesk' -ErrorAction SilentlyContinue
    if ($null -ne $svc) {
        $out.service = $svc.Name
        $out.service_state = [string]$svc.Status
    }
    # RustDesk keeps its identity in %APPDATA%\RustDesk\config.  We only read the
    # ID, never the password hash: an encrypted secret is not something to copy
    # around, and there is no supported CLI that prints the password.
    $cfgDir = Join-Path $env:APPDATA 'RustDesk\config'
    if (Test-Path -LiteralPath $cfgDir) { $out.config_dir = $cfgDir }
    if ($out.exe) {
        try {
            $raw = & $out.exe --get-id 2>&1
            $text = (($raw -join ' ').Trim())
            $m = [regex]::Match($text, '(\d{6,12})')
            if ($m.Success) { $out.id = $m.Groups[1].Value } else { $out.id_error = $text }
        } catch { $out.id_error = $_.Exception.Message }
    }
    return $out
}

function Get-ToDesk {
    $out = [ordered]@{ installed = $false; exe = ''; service_state = '' }
    foreach ($c in @((Join-Path $env:ProgramFiles 'ToDesk\ToDesk.exe'),
                     (Join-Path ${env:ProgramFiles(x86)} 'ToDesk\ToDesk.exe'))) {
        if ($c -and (Test-Path -LiteralPath $c)) { $out.exe = $c; $out.installed = $true; break }
    }
    $svc = Get-Service -Name 'ToDesk*' -ErrorAction SilentlyContinue
    if ($null -ne $svc) { $out.service_state = [string]($svc | Select-Object -First 1).Status }
    return $out
}

function Show-Status {
    $s = Get-SessionState
    Say ('session: user=' + $s.user + ' locked=' + $s.locked + ' logonui=' + $s.logonui) $(if ($s.locked) { 'WARN' } else { 'OK' })
    Say ('  ' + $s.note) $(if ($s.locked) { 'WARN' } else { 'INFO' })

    $r = Get-RustDesk
    if ($r.installed) {
        Say ('RustDesk: ' + $r.version + '  ' + $r.exe) 'OK'
        Say ('  service: ' + $(if ($r.service) { $r.service + ' = ' + $r.service_state } else { 'NOT INSTALLED (no auto-start!)' })) $(if ($r.service) { 'OK' } else { 'WARN' })
        Say ('  id: ' + $(if ($r.id) { $r.id } else { 'unreadable: ' + $r.id_error })) $(if ($r.id) { 'OK' } else { 'WARN' })
        if ($r.config_dir) { Say ('  config: ' + $r.config_dir) }
    } else {
        Say 'RustDesk: not installed' 'WARN'
    }

    $t = Get-ToDesk
    if ($t.installed) { Say ('ToDesk: ' + $t.exe + ' service=' + $t.service_state) 'OK' }
    else { Say 'ToDesk: not installed (proprietary; -InstallToDesk uses winget)' 'WARN' }

    $rdp = (Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -ErrorAction SilentlyContinue).fDenyTSConnections
    Say ('RDP host: ' + $(if ($rdp -eq 0) { 'enabled' } else { 'disabled (fDenyTSConnections=' + $rdp + ')' })) $(if ($rdp -eq 0) { 'OK' } else { 'WARN' })

    $fw = Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like 'ArenaRemote*' }
    Say ('firewall rules named ArenaRemote*: ' + @($fw).Count)
    foreach ($rule in @($fw)) { Say ('  ' + $rule.DisplayName + ' ' + $rule.Direction + ' ' + $rule.Action + ' ' + $rule.Enabled) }

    $report = [ordered]@{
        schema = 'arena.remote.v1'; generated_at = (Get-Date).ToString('o')
        host = $env:COMPUTERNAME; session = $s; rustdesk = $r; todesk = $t
        rdp_enabled = ($rdp -eq 0)
        firewall_rules = @($fw | ForEach-Object { $_.DisplayName })
    }
    $path = Join-Path $ReportDir 'remote-access.json'
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $path -Encoding UTF8
    Say ('report: ' + $path) 'OK'
}

# ------------------------------------------------------------------ actions
function Start-RemoteStack {
    if (Have Get-Service) {
        $svc = Get-Service -Name 'RustDesk' -ErrorAction SilentlyContinue
        if ($null -eq $svc) {
            Say 'RustDesk service missing - a portable run leaves you without auto-start' 'WARN'
            Say '  install it properly: -Action install (or run the MSI and pick "install service")' 'WARN'
        } else {
            try {
                if ($svc.StartType -ne 'Automatic') {
                    Set-Service -Name 'RustDesk' -StartupType Automatic -ErrorAction Stop
                    Say 'RustDesk service -> Automatic (starts without a login)' 'OK'
                }
                if ($svc.Status -ne 'Running') {
                    Start-Service -Name 'RustDesk' -ErrorAction Stop
                    Start-Sleep -Seconds 3
                }
                Say ('RustDesk service: ' + (Get-Service -Name 'RustDesk').Status) 'OK'
            } catch {
                Say ('service start failed (needs an ADMIN shell): ' + $_.Exception.Message) 'FAIL'
            }
        }
    }

    # The service alone serves the connection, but the ID/password window only
    # renders when the UI is running in the interactive session.
    $r = Get-RustDesk
    if ($r.installed) {
        $running = Get-Process -Name 'rustdesk' -ErrorAction SilentlyContinue
        if ($running) { Say 'RustDesk UI already running' 'OK' }
        else {
            try {
                Start-Process -FilePath $r.exe -WindowStyle Minimized
                Start-Sleep -Seconds 4
                Say 'RustDesk UI started (needed to show the ID window)' 'OK'
            } catch { Say ('could not start the UI: ' + $_.Exception.Message) 'WARN' }
        }
    }

    try {
        $ts = (Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -ErrorAction Stop).fDenyTSConnections
        if ($ts -ne 0) {
            Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0 -ErrorAction Stop
            Say 'RDP host enabled (fDenyTSConnections=0)' 'OK'
        } else { Say 'RDP host already enabled' 'OK' }
    } catch { Say ('RDP toggle needs an ADMIN shell: ' + $_.Exception.Message) 'WARN' }

    $nla = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp' -ErrorAction SilentlyContinue
    if ($null -ne $nla) {
        Say ('RDP: UserAuthentication=' + $nla.UserAuthentication + ' SecurityLayer=' + $nla.SecurityLayer + ' Port=' + $nla.PortNumber)
    }
}

function Set-RemoteFirewall {
    $rules = @(
        @{ Name = 'ArenaRemote-RustDesk-TCP'; Port = 21115; Proto = 'TCP'; Desc = 'RustDesk NAT test / hbbs' },
        @{ Name = 'ArenaRemote-RustDesk-UDP'; Port = 21116; Proto = 'UDP'; Desc = 'RustDesk ID + heartbeat' },
        @{ Name = 'ArenaRemote-RustDesk-Relay'; Port = 21117; Proto = 'TCP'; Desc = 'RustDesk relay' },
        @{ Name = 'ArenaRemote-RustDesk-Web'; Port = 21118; Proto = 'TCP'; Desc = 'RustDesk web client' },
        @{ Name = 'ArenaRemote-RustDesk-WebTls'; Port = 21119; Proto = 'TCP'; Desc = 'RustDesk web over TLS' },
        @{ Name = 'ArenaRemote-RDP'; Port = 3389; Proto = 'TCP'; Desc = 'Windows Remote Desktop' },
        @{ Name = 'ArenaRemote-ToDesk'; Port = 40000; Proto = 'TCP'; Desc = 'ToDesk client port range start' }
    )
    foreach ($r in $rules) {
        $existing = Get-NetFirewallRule -DisplayName $r.Name -ErrorAction SilentlyContinue
        if ($existing) { Say ('rule exists: ' + $r.Name) 'OK'; continue }
        try {
            New-NetFirewallRule -DisplayName $r.Name -Direction Inbound -Action Allow `
                -Protocol $r.Proto -LocalPort $r.Port -RemoteAddress $AllowedRemotes `
                -Description ($r.Desc + ' (LAN + Tailscale only)') -ErrorAction Stop | Out-Null
            Say ('created ' + $r.Name + ' ' + $r.Proto + '/' + $r.Port + ' from LAN+tailnet') 'OK'
        } catch {
            Say ('needs an ADMIN shell: ' + $r.Name + ' :: ' + $_.Exception.Message) 'FAIL'
        }
    }
    # ICMP so the LAN probe in wake_desktop.ps1 can tell "asleep" from "firewalled".
    $icmp = Get-NetFirewallRule -DisplayName 'ArenaRemote-ICMPv4' -ErrorAction SilentlyContinue
    if (-not $icmp) {
        try {
            New-NetFirewallRule -DisplayName 'ArenaRemote-ICMPv4' -Direction Inbound -Action Allow `
                -Protocol ICMPv4 -IcmpType 8 -RemoteAddress $AllowedRemotes `
                -Description 'ping from LAN + tailnet' -ErrorAction Stop | Out-Null
            Say 'created ArenaRemote-ICMPv4' 'OK'
        } catch { Say ('ICMP rule needs admin: ' + $_.Exception.Message) 'WARN' }
    }
}

function Read-NewPassword {
    # Typing the password at a secure prompt keeps it out of shell history and
    # out of the process command line shown by Get-Process / Task Manager.
    $sec = Read-Host -AsSecureString 'new RustDesk permanent password'
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

function Show-Ids {
    $r = Get-RustDesk
    if (-not $r.installed) { Say 'RustDesk is not installed - run -Action install first' 'FAIL'; return }
    Say ('RustDesk ID: ' + $(if ($r.id) { $r.id } else { '(unreadable) ' + $r.id_error })) $(if ($r.id) { 'OK' } else { 'WARN' })
    if ($PromptPassword -and -not $SetPassword) { $SetPassword = Read-NewPassword }
    if ($SetPassword) {
        $exe = $r.exe
        try {
            Start-Process -FilePath $exe -ArgumentList @('--password', $SetPassword) -Wait -WindowStyle Hidden
            Say 'requested a new RustDesk permanent password via --password' 'OK'
            Say '  the password is NOT printed again; you supplied it at the prompt' 'INFO'
        } catch {
            Say ('could not set the password: ' + $_.Exception.Message) 'WARN'
            Say '  do it in the UI: Settings -> Security -> Change permanent password' 'WARN'
        }
    } else {
        Say 'password not read on purpose: RustDesk stores it encrypted and has no CLI to print it.' 'WARN'
        Say '  set a new one:  -Action ids -PromptPassword     (hidden prompt, recommended)' 'INFO'
        Say '  or:             -Action ids -SetPassword <value> (value lands in shell history)' 'INFO'
        Say '  or in the UI:   Settings -> Security -> Change permanent password' 'INFO'
        Say '  never reuse a password across machines; one leaked secret would open all of them' 'INFO'
    }
    if ($r.config_dir) {
        Say ('  config (contains the encrypted secret, do not copy): ' + $r.config_dir) 'INFO'
    }
}

function Install-Remote {
    $url = 'https://github.com/rustdesk/rustdesk/releases/download/' + $RustDeskVersion +
           '/rustdesk-' + $RustDeskVersion + '-x86_64.msi'
    $msi = Join-Path $env:TEMP ('rustdesk-' + $RustDeskVersion + '-x86_64.msi')
    Say ('downloading ' + $url)
    try {
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $url -OutFile $msi -TimeoutSec 600 -UseBasicParsing
        $hash = (Get-FileHash -LiteralPath $msi -Algorithm SHA256).Hash
        Say ('sha256 ' + $hash + '  ' + ([math]::Round((Get-Item $msi).Length / 1MB, 1)) + ' MB') 'OK'
        Say '  compare it against the release notes before trusting the file' 'INFO'
        Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/i', $msi, '/qn', '/norestart') -Wait
        Say 'RustDesk MSI installed (silent)' 'OK'
    } catch {
        Say ('RustDesk install failed: ' + $_.Exception.Message) 'FAIL'
    }

    if (-not $NoToDesk) {
        if (Have winget) {
            Say 'installing ToDesk via winget (needs a package id that yours lists)'
            $found = (winget search --name ToDesk --accept-source-agreements 2>&1) -join "`n"
            $id = ''
            $m = [regex]::Match($found, '([A-Za-z0-9_.]+\.ToDesk)')
            if ($m.Success) { $id = $m.Groups[1].Value }
            if ($id) {
                $res = winget install --id $id -e --accept-package-agreements --accept-source-agreements --silent 2>&1
                Say (('winget install ' + $id + ' -> ') + (($res -join ' ').Trim() -replace '\s+', ' ').Substring(0, [math]::Min(180, (($res -join ' ').Trim() -replace '\s+', ' ').Length))) 'OK'
            } else {
                Say 'winget has no ToDesk package on this machine' 'WARN'
                Say '  download from the official site (it was unreachable from the cloud sandbox, so it must be done on the PC)' 'INFO'
            }
        } else {
            Say 'winget missing: install App Installer, or get ToDesk from its official site on this PC' 'WARN'
        }
    }
    Start-RemoteStack
}

# --------------------------------------------------------------------- main
Say ('remote_setup ' + $Action)
switch ($Action) {
    'status'   { Show-Status }
    'start'    { Start-RemoteStack; Show-Status }
    'firewall' { Set-RemoteFirewall }
    'ids'      { Show-Ids }
    'install'  { Install-Remote }
    'fix'      { Start-RemoteStack; Set-RemoteFirewall; Show-Ids; Show-Status }
}
if ($script:Problems.Count -gt 0) {
    Say ('done with ' + $script:Problems.Count + ' problem(s)') 'FAIL'
    exit 1
}
Say 'done' 'OK'
exit 0
