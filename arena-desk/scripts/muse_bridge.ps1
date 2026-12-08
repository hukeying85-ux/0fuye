#Requires -Version 5.1
<#
.SYNOPSIS
    Tailscale doorbell between Muse, the desktop and this laptop.

.DESCRIPTION
    The queue is the git mailbox; this script only makes the OTHER side look
    sooner.  It never carries task content (that rule comes from
    muse-relay/RELAY.md in Drive, sections 6, 7 and 10):

        status   who is online in the tailnet, with their 100.x address
        poke     tailscale ping the target (opens the NAT path), then POST a
                 one-word event to MUSE_POKE_URL if it is configured
        heal     restart the tailscale service when the local node is offline
        list     a compact table instead of raw JSON

    Credentials come from the environment only (MUSE_POKE_URL /
    MUSE_POKE_TOKEN); nothing is written to disk and nothing is echoed.

.PARAMETER Action
    status / poke / heal / list.  Default status.

.PARAMETER Target
    Node name or the start of its tailnet IP.  `muse` and `desk` are aliases
    for the default hosts (MUSE_HOST / DESK_HOST environment variables).

.PARAMETER Dispatch
    With -Action poke: also queue one ping through tools/desk.py (real receipt,
    so `poke` leaves evidence instead of a warm feeling).

.EXAMPLE
    powershell -File arena-desk\scripts\muse_bridge.ps1 -Action status

.EXAMPLE
    powershell -File arena-desk\scripts\muse_bridge.ps1 -Action poke -Target muse
#>
[CmdletBinding()]
param(
    [ValidateSet('status', 'poke', 'heal', 'list')]
    [string]$Action = 'status',
    [string]$Target = '',
    [string]$RepoPath = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [switch]$Dispatch
)

$ErrorActionPreference = 'Continue'
function Say([string]$Text, [string]$Level = 'INFO') {
    Write-Host ("[{0}] {1,-5} {2}" -f (Get-Date).ToString('HH:mm:ss'), $Level, $Text)
}

function Get-Tailscale {
    if (-not (Get-Command tailscale -ErrorAction SilentlyContinue)) {
        Say 'tailscale CLI not found on PATH (install it, or use the git mailbox only)' 'FAIL'
        return $null
    }
    $raw = & tailscale status --json 2>&1
    if ($LASTEXITCODE -ne 0) {
        $first = (($raw -join ' ').Trim())
        if ($first.Length -gt 200) { $first = $first.Substring(0, 200) }
        Say ('tailscale status failed: ' + $first) 'FAIL'
        return $null
    }
    try { return (($raw -join "`n") | ConvertFrom-Json) } catch {
        Say 'tailscale status --json did not parse' 'FAIL'
        return $null
    }
}

function Get-Nodes($status) {
    $nodes = @()
    if ($null -eq $status) { return $nodes }
    if ($status.Self) {
        $nodes += [pscustomobject]@{
            Name = 'self:' + $status.Self.HostName; Ip = ($status.Self.TailscaleIPs | Select-Object -First 1)
            Online = $true; Os = $status.Self.OS
        }
    }
    if ($status.Peer) {
        foreach ($prop in $status.Peer.PSObject.Properties) {
            $peer = $prop.Value
            $nodes += [pscustomobject]@{
                Name = [string]$peer.HostName
                Ip = ($peer.TailscaleIPs | Select-Object -First 1)
                Online = [bool]$peer.Online
                Os = [string]$peer.OS
            }
        }
    }
    return $nodes
}

function Resolve-Target([string]$Want) {
    if (-not $Want) { return $null }
    $aliases = @{
        'muse' = [string]$env:MUSE_HOST
        'desk' = if ($env:DESK_HOST) { [string]$env:DESK_HOST } else { 'DESKTOP-IEUDGS5' }
    }
    $key = $Want.ToLower()
    if ($aliases.ContainsKey($key) -and $aliases[$key]) { $Want = [string]$aliases[$key] }
    $status = Get-Tailscale
    $nodes = Get-Nodes $status
    foreach ($node in $nodes) {
        if ($node.Name -and ($node.Name.ToLower() -like ('*' + $Want.ToLower() + '*'))) { return $node }
        if ($node.Ip -and $node.Ip.StartsWith($Want)) { return $node }
    }
    return $null
}

function Show-Nodes {
    $status = Get-Tailscale
    if ($null -eq $status) { return }
    $nodes = Get-Nodes $status
    if ($Action -eq 'list') {
        $nodes | Format-Table Name, Ip, Online, Os -AutoSize
        return
    }
    Say ('tailnet: ' + $status.MagicDNSSuffix + '  backend=' + $status.BackendState)
    foreach ($node in $nodes) {
        $state = if ($node.Online) { 'online' } else { 'OFFLINE' }
        $level = if ($node.Online) { 'OK' } else { 'WARN' }
        Say ('  {0,-34} {1,-16} {2,-8} {3}' -f $node.Name, $node.Ip, $state, $node.Os) $level
    }
    if ($nodes.Count -le 1) {
        Say 'only this node is visible - the other side is signed out or off' 'WARN'
    }
}

function Send-Poke([string]$Event, [string]$From, [string]$To) {
    $url = [string]$env:MUSE_POKE_URL
    if (-not $url) {
        Say 'MUSE_POKE_URL not set - skipping HTTP poke (tailscale ping already done)' 'WARN'
        return $false
    }
    $body = @{ from = $From; to = $To; event = $Event; at = (Get-Date).ToUniversalTime().ToString('o') } |
        ConvertTo-Json -Compress
    $headers = @{}
    if ($env:MUSE_POKE_TOKEN) { $headers['x-poke-token'] = [string]$env:MUSE_POKE_TOKEN }
    try {
        # The payload is an event name only. No task id, no path, no content.
        $resp = Invoke-WebRequest -Uri $url -Method Post -Body $body -ContentType 'application/json' `
            -Headers $headers -TimeoutSec 12 -UseBasicParsing
        Say ('poke delivered: ' + [int]$resp.StatusCode) 'OK'
        return $true
    } catch {
        Say ('poke failed: ' + $_.Exception.Message) 'WARN'
        return $false
    }
}

function Invoke-Poke([string]$Want) {
    $node = Resolve-Target $Want
    if ($null -eq $node) {
        Say ('target not in the tailnet: ' + $Want) 'FAIL'
        return
    }
    if (-not $node.Online) {
        Say ($node.Name + ' is OFFLINE in the tailnet - a poke cannot wake a signed-out node') 'WARN'
        return
    }
    Say ('poking ' + $node.Name + ' (' + $node.Ip + ')')
    $ping = & tailscale ping --c 3 --timeout 3s $node.Ip 2>&1
    $ok = ($LASTEXITCODE -eq 0)
    Say ('tailscale ping: ' + (($ping -join ' | '))) $(if ($ok) { 'OK' } else { 'WARN' })
    if ($ok) { [void](Send-Poke -Event 'pull' -From $env:COMPUTERNAME -To $node.Name) }

    if ($Dispatch) {
        $desk = Join-Path $RepoPath 'tools\desk.py'
        if (Test-Path -LiteralPath $desk) {
            $py = if (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { 'python' }
            $out = & $py -3 $desk run ping --timeout 120 --no-wait --note ('muse_bridge poke from ' + $env:COMPUTERNAME) 2>&1
            Say ('queued: ' + (($out -join ' ').Trim())) 'OK'
        } else { Say ('tools/desk.py missing under ' + $RepoPath) 'WARN' }
    }
}

function Invoke-Heal {
    $status = Get-Tailscale
    if ($null -eq $status) { return }
    if ($status.BackendState -eq 'Running' -and $status.Self.Online) {
        Say 'local node is online; nothing to heal' 'OK'
        return
    }
    Say ('local backend=' + $status.BackendState + ' - restarting the service') 'WARN'
    foreach ($svc in @('Tailscale', 'tailscaled')) {
        $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
        if ($null -ne $s) {
            try {
                Restart-Service -Name $svc -Force -ErrorAction Stop
                Say ('restarted service ' + $svc) 'OK'
                Start-Sleep -Seconds 4
                return
            } catch {
                Say ('restart ' + $svc + ' needs an ADMIN shell: ' + $_.Exception.Message) 'WARN'
            }
        }
    }
}

# --------------------------------------------------------------------- main
Say ('muse_bridge ' + $Action + '  repo=' + $RepoPath)
switch ($Action) {
    'status' { Show-Nodes }
    'list'   { Show-Nodes }
    'poke'   { if ($Target) { Invoke-Poke $Target } else { Say 'poke needs -Target (muse / desk / a name)' 'FAIL' } }
    'heal'   { Invoke-Heal }
}
