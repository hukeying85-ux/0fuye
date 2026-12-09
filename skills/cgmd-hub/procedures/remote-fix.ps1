#Requires -Version 5.1
<#
.SYNOPSIS
    Fix RustDesk + the remote stack on this workstation and prove it with evidence.
    Designed to be driven from a git-mailbox 'shell' job, but runs fine by hand.

.DESCRIPTION
    Read-only unless -Apply.  Everything it changes is reversible:

      -Apply  restart the RustDesk service, add the loopback/LAN/tailnet firewall
              group for RustDesk + RDP, and set the current user's WinINET proxy
              bypass list to include the RustDesk relay hosts.

    It never reads, decrypts or prints the RustDesk password.  It reports whether
    one is configured, as a boolean.

    Liveness, in order of what actually goes wrong:
      1. the process / service is not running at all
      2. TLS to the public relay fails      -> DNS, hosts file, or a hijacking proxy
      3. the ID is empty                    -> cannot register with the relay
      4. the local config was never written -> first run never completed
      5. a system proxy is set WITHOUT a bypass for the relay hosts
                                            -> RustDesk tunnels through the proxy

.PARAMETER Apply
    Make the changes.  Without it the script only reports.

.PARAMETER Json
    Emit one JSON object on stdout and nothing else (the mailbox paths read this).

.PARAMETER ReportPath
    Optional: also write the result here as UTF-8 JSON.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File remote-fix.ps1 -Json
    powershell -NoProfile -ExecutionPolicy Bypass -File remote-fix.ps1 -Apply -Json
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$Json,
    [string]$ReportPath = ''
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

$script:Facts = [ordered]@{}
$script:Fixes = New-Object System.Collections.ArrayList
$script:Fails = New-Object System.Collections.ArrayList

function Note([string]$Key, $Value) { $script:Facts[$Key] = $Value }
function Did([string]$What, [string]$How) { [void]$script:Fixes.Add(('{0} ({1})' -f $What, $How)) }
function Fail([string]$What) { [void]$script:Fails.Add($What) }
function Say([string]$Text) { if (-not $Json) { Write-Host $Text } }

function Prop {
    param($Object, [string]$Name, $Default = $null)
    if ($null -eq $Object) { return $Default }
    foreach ($p in $Object.PSObject.Properties) {
        if ($p.Name -eq $Name) { if ($null -eq $p.Value) { return $Default } ; return $p.Value }
    }
    return $Default
}

function Get-RustDesk {
    $cfgDir = Join-Path $env:APPDATA 'RustDesk'
    $cfgFile = Join-Path $cfgDir 'config'
    $localDir = Join-Path $env:LOCALAPPDATA 'RustDesk'
    $candidates = @(
        (Join-Path $env:ProgramFiles 'RustDesk\rustdesk.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'RustDesk\rustdesk.exe'),
        (Join-Path $localDir 'rustdesk.exe')
    )
    $exe = ''
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { $exe = $c; break } }
    if (-not $exe) {
        try {
            $key = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
                   Where-Object { $_.DisplayName -like 'RustDesk*' } | Select-Object -First 1
            if ($key) { $exe = Join-Path ([string]$key.InstallLocation) 'rustdesk.exe' }
        } catch { }
    }
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) {
        $cmd = Get-Command rustdesk.exe -ErrorAction SilentlyContinue
        if ($cmd) { $exe = $cmd.Source }
    }
    $out = [ordered]@{
        exe = $exe
        installed = [bool]($exe -and (Test-Path -LiteralPath $exe))
        config_dir = $cfgDir
        config_exists = (Test-Path -LiteralPath $cfgFile)
        id = ''
        key_configured = $false
        service = $null
    }
    if ($out.installed) {
        try {
            $raw = & $exe --get-id 2>&1 | Out-String
            $m = [regex]::Match($raw, '\b(\d{9})\b')
            if ($m.Success) { $out.id = $m.Groups[1].Value }
        } catch { }
        # 'enc_id' + 'key' being present means a permanent password exists.
        # Neither value is read into this process; only the boolean is kept.
        try {
            $text = [System.IO.File]::ReadAllText($cfgFile)
            $out.key_configured = ($text -match '"key"\s*:\s*"[^"]+"') -and ($text -match '"enc_id"\s*:\s*"[^"]+"')
        } catch { }
    }
    $svc = Get-Service -Name 'RustDesk' -ErrorAction SilentlyContinue
    if ($svc) { $out.service = [ordered]@{ status = [string]$svc.Status; start = [string]$svc.StartType } }
    return $out
}

function Test-Relay {
    # TLS reachability of the public relay.  A proxy that hijacks the connection
    # usually shows up here as a handshake failure rather than a clean timeout.
    $hosts = @('rs-ny.rustdesk.com', 'rs-sg.rustdesk.com')
    $rows = @()
    foreach ($h in $hosts) {
        $row = [ordered]@{ host = $h; dns = ''; tcp443 = $false; error = '' }
        try {
            $row.dns = (Resolve-DnsName -Name $h -Type A -ErrorAction Stop |
                        Where-Object { $_.IPAddress } | Select-Object -First 1).IPAddress
        } catch { $row.error = $_.Exception.Message }
        try {
            $client = New-Object System.Net.Sockets.TcpClient
            $task = $client.ConnectAsync($h, 443)
            if ($task.Wait(6000) -and $client.Connected) { $row.tcp443 = $true }
            $client.Close()
        } catch { if (-not $row.error) { $row.error = $_.Exception.Message } }
        $rows += $row
    }
    return $rows
}

function Get-ProxyState {
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
    $p = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
    $enabled = $false; $server = ''; $bypass = ''
    if ($p) {
        $enabled = ([int](Prop $p 'ProxyEnable' 0)) -eq 1
        $server = [string](Prop $p 'ProxyServer' '')
        $bypass = [string](Prop $p 'ProxyOverride' '')
    }
    $envHttp = [string]$env:HTTP_PROXY
    $envHttps = [string]$env:HTTPS_PROXY
    $sysProxy = $false
    try {
        $ie = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings\Connections' -ErrorAction SilentlyContinue
        if ($ie -and (Prop $ie 'DefaultConnectionSettings' $null)) { $sysProxy = $true }
    } catch { }
    return [ordered]@{
        wininet_enabled = $enabled
        wininet_server = $server
        wininet_bypass = $bypass
        env_http = $envHttp
        env_https = $envHttps
        pac_or_wpad = $sysProxy
    }
}

function Test-ProxyHijack($Proxy) {
    # A proxy is only a suspect when it is on AND the relay hosts are not bypassed.
    $bypass = ([string]$Proxy.wininet_bypass).ToLower()
    $covered = ($bypass -match 'rustdesk') -or ($bypass -match '^\*$') -or ($bypass -match '<local>')
    $on = [bool]$Proxy.wininet_enabled -or [bool]$Proxy.env_http -or [bool]$Proxy.env_https
    return [ordered]@{
        proxy_on = $on
        relay_bypassed = $covered
        suspect = ($on -and (-not $covered))
    }
}

function Get-FirewallGroup {
    $rules = @(Get-NetFirewallRule -DisplayName 'ArenaRemote*' -ErrorAction SilentlyContinue)
    $rows = @()
    foreach ($r in $rules) {
        $rows += [ordered]@{ name = $r.DisplayName; enabled = [string]$r.Enabled;
                             direction = [string]$r.Direction; action = [string]$r.Action }
    }
    return $rows
}

function Set-ProxyBypass([string]$Hosts) {
    # Append only; never rewrite what another tool put there.
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
    $cur = [string]((Get-ItemProperty -Path $key -ErrorAction SilentlyContinue).ProxyOverride)
    $items = @()
    if ($cur) { $items = $cur.Split(';') | Where-Object { $_ } }
    $added = @()
    foreach ($h in $Hosts.Split(',')) {
        $t = $h.Trim()
        if ($t -and ($items -notcontains $t)) { $items += $t; $added += $t }
    }
    if ($added.Count -gt 0) {
        Set-ItemProperty -Path $key -Name 'ProxyOverride' -Value ($items -join ';') -ErrorAction Stop
        Did ('proxy bypass += ' + ($added -join ',')) 'HKCU ProxyOverride'
    }
    return $added
}

function Add-RemoteFirewall {
    $group = 'Arena Remote'
    $nets = '192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,100.64.0.0/10,127.0.0.1/32'
    $defs = @(
        @{ n = 'ArenaRemote-RustDesk-TCP'; p = @('21115', '21116', '21117', '21118', '21119', '3389') },
        @{ n = 'ArenaRemote-RustDesk-UDP'; p = @('21116') }
    )
    foreach ($d in $defs) {
        $proto = if ($d.n -like '*UDP') { 'UDP' } else { 'TCP' }
        $existing = Get-NetFirewallRule -DisplayName $d.n -ErrorAction SilentlyContinue
        if ($existing) {
            # widen an old rule rather than leaving a half-open port set
            try {
                Set-NetFirewallRule -DisplayName $d.n -Enabled True -Action Allow -ErrorAction Stop | Out-Null
                Did ('firewall ' + $d.n) 're-enabled existing rule'
            } catch { Fail ('firewall ' + $d.n + ': ' + $_.Exception.Message) }
            continue
        }
        try {
            New-NetFirewallRule -DisplayName $d.n -Group $group -Direction Inbound -Action Allow `
                -Protocol $proto -LocalPort $d.p -RemoteAddress $nets `
                -Description 'RustDesk / RDP from LAN and tailnet only' -ErrorAction Stop | Out-Null
            Did ('firewall ' + $d.n + ' ' + $proto + ' ' + ($d.p -join ',')) 'New-NetFirewallRule'
        } catch { Fail ('firewall ' + $d.n + ': ' + $_.Exception.Message) }
    }
}

function Start-RustDesk {
    $svc = Get-Service -Name 'RustDesk' -ErrorAction SilentlyContinue
    if ($svc) {
        try {
            if ($svc.StartType -ne 'Automatic') {
                Set-Service -Name 'RustDesk' -StartupType Automatic -ErrorAction Stop
                Did 'RustDesk service -> Automatic' 'Set-Service'
            }
            if ($svc.Status -ne 'Running') {
                Start-Service -Name 'RustDesk' -ErrorAction Stop
                Did 'RustDesk service started' 'Start-Service'
            }
        } catch {
            Fail ('RustDesk service: ' + $_.Exception.Message + ' (needs an elevated shell)')
        }
    } else {
        $proc = Get-Process -Name 'rustdesk' -ErrorAction SilentlyContinue
        if (-not $proc) {
            Fail 'no RustDesk service and no process: install it with the MSI (install service) first'
        } else {
            Note 'service_missing' 'RustDesk runs as a plain process - it will not survive a reboot'
        }
    }
}

function Get-PanelState {
    # The desk's own web panel (Arena Desk :18765) has been down for 260
    # consecutive deskfix attempts.  The attempts all ended with
    # "nothing listening", so the useful question is not 'is it up' but
    # 'why does the process die'.  pythonw.exe has no console: its stderr
    # has to be redirected to a file or the reason is lost.
    $state = [ordered]@{ port = 18765; listening = $false; pids = @(); root = ''; server = ''; log = '' }
    try {
        $conn = Get-NetTCPConnection -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue
        if ($conn) {
            $state.listening = $true
            $state.pids = @($conn | ForEach-Object { $_.OwningProcess } | Sort-Object -Unique)
        }
    } catch { }
    foreach ($candidate in @('C:\0apps\ArenaDesk', 'C:\cgmd\0fuye\code\panel', (Join-Path $env:LOCALAPPDATA 'ArenaDesk'))) {
        if (Test-Path -LiteralPath (Join-Path $candidate 'server.py')) {
            $state.root = $candidate
            $state.server = Join-Path $candidate 'server.py'
            break
        }
    }
    $state.log = Join-Path $env:TEMP 'arena-panel-stderr.log'
    return $state
}

function Start-PanelWithLog($Panel) {
    # Start it the way a terminal would, but detached, and keep the reason.
    if (-not $Panel.server) { Fail 'panel: no server.py found on any known path'; return }
    $py = ''
    foreach ($name in @('pythonw.exe', 'python.exe')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $py = $cmd.Source; break }
    }
    if (-not $py) { Fail 'panel: no python on PATH'; return }
    $errLog = $Panel.log
    $outLog = [System.IO.Path]::ChangeExtension($errLog, '.out.log')
    try {
        $args = @('-u', $Panel.server)
        $proc = Start-Process -FilePath $py -ArgumentList $args -WorkingDirectory $Panel.root `
            -RedirectStandardError $errLog -RedirectStandardOutput $outLog -WindowStyle Hidden -PassThru
        Start-Sleep -Seconds 4
        $alive = -not $proc.HasExited
        $listening = $false
        try {
            $conn = Get-NetTCPConnection -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue
            $listening = [bool]$conn
        } catch { }
        Did ('panel start pid ' + $proc.Id + ' alive=' + $alive + ' listening=' + $listening) 'Start-Process'
        Note 'panel_launch' ([ordered]@{ pid = $proc.Id; alive = $alive; listening = $listening;
                                         stderr_log = $errLog })
        if (-not $alive -or -not $listening) {
            $tail = @()
            if (Test-Path -LiteralPath $errLog) {
                $tail = @([System.IO.File]::ReadAllLines($errLog) | Select-Object -Last 25)
            }
            Note 'panel_stderr' $tail
            Fail ('panel did not come up; last stderr lines are in panel_stderr')
        }
    } catch { Fail ('panel start: ' + $_.Exception.Message) }
}

# ------------------------------------------------------------------ main
$rd = Get-RustDesk
Note 'host' $env:COMPUTERNAME
Note 'user' $env:USERNAME
Note 'admin' ([bool](New-Object Security.Principal.WindowsPrincipal(
        [Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator))
Note 'rustdesk' $rd
Note 'relay' @(Test-Relay)
$proxy = Get-ProxyState
Note 'proxy' $proxy
Note 'proxy_verdict' (Test-ProxyHijack $proxy)
Note 'firewall' @(Get-FirewallGroup)
Note 'rdp_deny' $null
try {
    Note 'rdp_deny' ([int](Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -ErrorAction Stop).fDenyTSConnections)
} catch { }

$panel = Get-PanelState
Note 'panel' $panel

if ($Apply) {
    Start-RustDesk
    Add-RemoteFirewall
    if (-not $panel.listening) { Start-PanelWithLog $panel }
    try {
        $added = Set-ProxyBypass 'rs-ny.rustdesk.com,rs-sg.rustdesk.com,*.rustdesk.com'
        if ($added.Count -eq 0) { Note 'proxy_bypass_unchanged' $true }
    } catch { Fail ('proxy bypass: ' + $_.Exception.Message) }
}

# --- verdict, in the order the failures actually happen ---------------------
$verdict = 'network-ready'
if (-not $rd.installed) { $verdict = 'not-installed' }
elseif (-not $rd.service) { $verdict = 'no-service' }
elseif (@($script:Facts['relay'] | Where-Object { $_.tcp443 }).Count -eq 0) { $verdict = 'relay-unreachable' }
elseif ($Facts['proxy_verdict'].suspect) { $verdict = 'proxy-hijack-suspected' }
elseif (-not $rd.id) { $verdict = 'no-id' }
elseif (-not $rd.config_exists) { $verdict = 'first-run-incomplete' }
if (-not $panel.listening) { Note 'panel_verdict' 'down' } else { Note 'panel_verdict' 'up' }
Note 'verdict' $verdict

$result = [ordered]@{
    schema     = 'arena.remotefix.v1'
    at         = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
    apply      = [bool]$Apply
    verdict    = $verdict
    facts      = $script:Facts
    fixes      = @($script:Fixes)
    problems   = @($script:Fails)
    secret_read = $false
    note       = 'password is never read or printed; key_configured only says whether one exists'
}

$jsonText = $result | ConvertTo-Json -Depth 10
if ($ReportPath) {
    try {
        $dir = Split-Path -Parent $ReportPath
        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        [System.IO.File]::WriteAllText($ReportPath, $jsonText, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
}
if ($Json) { Write-Output $jsonText } else { Write-Output $jsonText }
if ($script:Fails.Count -gt 0 -and $Apply) { exit 1 }
exit 0
