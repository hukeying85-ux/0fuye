#Requires -Version 5.1
<#
.SYNOPSIS
    Start the Arena Console on the desktop, bound to loopback only.
.DESCRIPTION
    This is a manual, process-only deployment. It does not create a scheduled
    task, registry Run entry, firewall rule, or LAN listener. If port 17900 is
    already owned by another application, the script refuses to stop it.
#>
[CmdletBinding()]
param(
    [string]$RepoPath = '',
    [string]$Branch = '',
    [switch]$Quiet
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Port = 17900
$BindAddress = '127.0.0.1'

function Say {
    param([string]$Message)
    if (-not $Quiet) { Write-Host $Message }
}

function Get-Listeners {
    $rows = @()
    $cmd = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
    if ($cmd) {
        try {
            foreach ($item in @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop)) {
                $rows += [pscustomobject]@{
                    Address = [string]$item.LocalAddress
                    Pid = [int]$item.OwningProcess
                }
            }
        } catch { }
    }
    if ($rows.Count -eq 0) {
        try {
            foreach ($line in @(& netstat.exe -ano -p tcp 2>$null)) {
                if ([string]$line -match '^\s*TCP\s+(\S+):17900\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                    $rows += [pscustomobject]@{ Address = [string]$matches[1]; Pid = [int]$matches[2] }
                }
            }
        } catch { }
    }
    return @($rows | Sort-Object Pid, Address -Unique)
}

function Get-ConsoleHealth {
    try {
        $response = Invoke-WebRequest -Uri ('http://127.0.0.1:' + $Port + '/api/health') `
            -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
        $body = $response.Content | ConvertFrom-Json
        return [pscustomobject]@{
            Ok = ($response.StatusCode -eq 200 -and [bool]$body.ok -and [int]$body.port -eq $Port)
            Server = [string]$response.Headers['Server']
        }
    } catch {
        return $null
    }
}

function Get-ProcessCommandLine {
    param([int]$ProcessId)
    try {
        $proc = Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + $ProcessId) -ErrorAction Stop
        return [string]$proc.CommandLine
    } catch {
        return ''
    }
}

function Stop-OwnedConsole {
    param([object[]]$Listeners, [string]$EntryPath)
    foreach ($listener in $Listeners) {
        $commandLine = Get-ProcessCommandLine -ProcessId $listener.Pid
        if (-not $commandLine -or $commandLine.IndexOf($EntryPath, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
            throw ('port 17900 is in use by PID ' + $listener.Pid + '; refusing to stop an unrelated process')
        }
    }
    foreach ($listener in $Listeners) {
        Stop-Process -Id $listener.Pid -Force -ErrorAction Stop
    }
    for ($i = 0; $i -lt 10; $i++) {
        if ((Get-Listeners).Count -eq 0) { return }
        Start-Sleep -Seconds 1
    }
    throw 'the previous Arena Console process did not release port 17900'
}

function Test-LoopbackListeners {
    param([object[]]$Listeners, [int]$ProcessId)
    if (-not $Listeners -or $Listeners.Count -eq 0) { return $false }
    foreach ($listener in $Listeners) {
        if ($listener.Pid -ne $ProcessId) { return $false }
        if ($listener.Address -notin @('127.0.0.1', '::1')) { return $false }
    }
    return $true
}

try {
    if (-not $RepoPath) { $RepoPath = (Join-Path $PSScriptRoot '..\..\..') }
    $repo = (Resolve-Path -LiteralPath $RepoPath).Path
    $entry = Join-Path (Join-Path $repo 'console') 'run.py'
    if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) { throw ('missing Console entry point: ' + $entry) }

    $headResult = & git -C $repo rev-parse --abbrev-ref HEAD 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'cannot read the desktop checkout branch' }
    $headBranch = ([string]$headResult).Trim()
    if ($Branch -and $headBranch -ne $Branch) {
        throw ('desktop checkout is on ' + $headBranch + ', expected ' + $Branch)
    }
    $headShaResult = & git -C $repo rev-parse --short HEAD 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'cannot read the desktop checkout commit' }
    $headSha = ([string]$headShaResult).Trim()

    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    $pythonArgs = @()
    if (-not $python) { $python = Get-Command python -ErrorAction SilentlyContinue }
    if (-not $python) {
        $python = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($python) { $pythonArgs += '-3' }
    }
    if (-not $python -or -not $python.Source) { throw 'Python 3 was not found on the desktop PATH' }

    $stateRoot = $env:LOCALAPPDATA
    if (-not $stateRoot) { $stateRoot = $env:TEMP }
    if (-not $stateRoot) { throw 'no writable per-user state directory is available' }
    $stateRoot = Join-Path $stateRoot 'ArenaConsole'
    New-Item -ItemType Directory -Path $stateRoot -Force | Out-Null

    $listeners = @(Get-Listeners)
    if ($listeners.Count -gt 0) {
        $health = Get-ConsoleHealth
        if (-not $health -or -not $health.Ok -or $health.Server -notlike 'ArenaConsole/*') {
            throw ('port 17900 is already in use; leaving the existing listener untouched')
        }
        $owned = $true
        foreach ($listener in $listeners) {
            $commandLine = Get-ProcessCommandLine -ProcessId $listener.Pid
            if (-not $commandLine -or $commandLine.IndexOf($entry, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
                $owned = $false
            }
        }
        if (-not $owned) { throw 'another Arena Console instance owns port 17900; leaving it untouched' }
        Stop-OwnedConsole -Listeners $listeners -EntryPath $entry
    }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $stdout = Join-Path $stateRoot ('console-' + $stamp + '.out.log')
    $stderr = Join-Path $stateRoot ('console-' + $stamp + '.err.log')
    $arguments = @($pythonArgs) + @(('"' + $entry + '"'), '--host', $BindAddress, '--port', [string]$Port)
    $proc = Start-Process -FilePath $python.Source -ArgumentList $arguments -WorkingDirectory $repo `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr

    $health = $null
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try { $proc.Refresh() } catch { }
        if ($proc.HasExited) { break }
        $health = Get-ConsoleHealth
        if ($health -and $health.Ok) { break }
    }
    if (-not $health -or -not $health.Ok) {
        $tail = ''
        if (Test-Path -LiteralPath $stderr) {
            $tail = [string]::Join(' | ', @([System.IO.File]::ReadAllLines($stderr) | Select-Object -Last 8))
        }
        try { if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } } catch { }
        throw ('Arena Console did not pass its loopback health check. ' + $tail)
    }

    $listeners = @(Get-Listeners)
    if (-not (Test-LoopbackListeners -Listeners $listeners -ProcessId $proc.Id)) {
        try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
        throw 'listener verification failed: the Console must be bound only to 127.0.0.1'
    }

    $report = [ordered]@{
        schema = 'arena.console.desktop-deploy.v1'
        status = 'ok'
        host = $env:COMPUTERNAME
        branch = $headBranch
        head = $headSha
        url = ('http://127.0.0.1:' + $Port)
        bind = $BindAddress
        port = $Port
        pid = [int]$proc.Id
        python = [string]$python.Source
        stdout_log = $stdout
        stderr_log = $stderr
        autostart = $false
        firewall_rule_added = $false
        reported_at = [DateTime]::UtcNow.ToString('o')
    }
    $reportPath = Join-Path $stateRoot 'deployment.json'
    [System.IO.File]::WriteAllText($reportPath, ($report | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
    Write-Output ($report | ConvertTo-Json -Compress -Depth 5)
    exit 0
} catch {
    $message = [string]$_.Exception.Message
    [Console]::Error.WriteLine($message)
    exit 8
}
