#Requires -Version 5.1
<#
.SYNOPSIS
    Claim jobs from the git mailbox and answer them on this workstation.

.DESCRIPTION
    The mailbox is a dedicated branch (default hub/mailbox) with

        inbox/<id>.json    request  (cgmd.mailbox.request.v1)
        outbox/<id>.json   result   (cgmd.mailbox.result.v1)

    Any agent session, on any branch, from any machine, can queue work with

        python3 -m core.hub_mailbox send --kind smoke --wait

    and this script (called by Invoke-CgmdPoll.ps1 every cycle) claims the job,
    runs it here on the Windows GROMACS / GPU, and publishes the answer back.
    Nothing is ever written to the caller's branch, so no rebase conflicts.

    Supported kinds: ping, selfcheck, smoke, sync, gmx, pipeline, files, comic, video,
    deskdiag, deskfix, shell (opt-in).  pipeline runs the whole Martini 3 chain with
    the NATIVE Windows python + gmx.exe (no WSL).  comic deploys the comic
    pipelines and provisions the local diffusion models, never a free-form shell.

.PARAMETER RepoPath
    Checkout of the hub (default C:\cgmd\0fuye from the config).

.PARAMETER Ref
    Mailbox branch, default hub/mailbox.

.PARAMETER MaxJobs
    How many jobs to run in this cycle (default 1: keep the poll responsive).

.PARAMETER MaxJobSeconds
    Hard ceiling per job; the request may ask for less, never for more.

.PARAMETER AllowShell
    Permit the shell kind.  Off by default: it is a remote code execution
    feature and has to be switched on deliberately.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File Invoke-CgmdMailbox.ps1 -MaxJobs 2
#>
[CmdletBinding()]
param(
    [string]$RepoPath = '',
    [string]$Branch = '',
    [string]$ConfigPath = '',
    [string]$HubRootPath = '',
    [string]$Ref = '',
    [string]$TargetBranch = '',
    [string]$TargetJob = '',
    [int]$MaxJobs = 1,
    [int]$MaxJobSeconds = 5400,
    [switch]$AllowShell,
    [switch]$Quiet
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:HubRoot = Split-Path -Parent $PSScriptRoot
if ($HubRootPath) { $script:HubRoot = $HubRootPath }
$script:StateDir = Join-Path $script:HubRoot 'state'
$script:LogDir = Join-Path $script:HubRoot 'logs'
$script:ScriptDir = $PSScriptRoot
if ($HubRootPath) { $script:ScriptDir = Join-Path $HubRootPath 'runner' }
$script:Worktree = Join-Path $script:StateDir 'mailbox'
$script:LedgerPath = Join-Path $script:StateDir 'mailbox-ledger.json'
$script:AttemptsPath = Join-Path $script:StateDir 'mailbox-attempts.json'
$script:PeerCursorPath = Join-Path $script:StateDir 'mailbox-peer-cursor.json'
$script:PeerRefCachePath = Join-Path $script:StateDir 'mailbox-peer-refs.json'
$script:PeerRefCache = @{}
$script:PeerBurstLimit = 3
$script:PeerJobSeconds = 0.0
$script:TargetReceipt = $null
$script:MaxAttempts = 3
# Every peer request gets its own ceiling; a short job must not shrink the next.
$script:MailboxJobCeiling = $MaxJobSeconds
$script:LastPath = Join-Path $script:StateDir 'mailbox-last.json'
$script:Stopped = $false
$script:PeerJobs = @()
$script:PeerAnswers = @()
$script:PeerInfo = @()
$script:MailboxLock = $null

foreach ($dir in @($script:StateDir, $script:LogDir)) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}

# The poll and the watchdog can race at the same instant.  A real exclusive
# file handle is the final arbiter; process names and stale PID files are not.
# The empty file remains on disk but Windows releases its handle on exit.
$lockPath = Join-Path $script:StateDir 'mailbox-run.lock'
try {
    $script:MailboxLock = [System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
} catch {
    $failure = $_.Exception
    if ($failure.InnerException) { $failure = $failure.InnerException }
    $native = [System.Runtime.InteropServices.Marshal]::GetHRForException($failure) -band 0xffff
    if ($native -eq 32 -or $native -eq 33) {
        if (-not $Quiet) { Write-Host 'another mailbox worker holds mailbox-run.lock; exiting without duplicating it' }
        exit 0
    }
    if (-not $Quiet) { Write-Host ('cannot open mailbox-run.lock: ' + $_.Exception.Message) }
    exit 7
}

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

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    try {
        $file = Join-Path $script:LogDir ('mailbox-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))
        [System.IO.File]::AppendAllText($file, $line + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
    if (-not $Quiet) { Write-Host $line }
}

function Read-JsonFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    try {
        return ($raw | ConvertFrom-Json)
    } catch {
        # Not JSON (a literal "False" once landed in results/status and made
        # every reader throw).  Treat it as missing, never as fatal.
        Write-Log ('ignoring a status file that is not JSON: ' + $Path) 'WARN'
        return $null
    }
}

function Write-JsonFile {
    param([string]$Path, $Data)
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, ($Data | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
}

function Get-Property {
    param($Object, [string]$Name, $Default = $null)
    if ($null -eq $Object) { return $Default }
    if ($Object -is [System.Collections.IDictionary]) {
        if ($Object.Contains($Name)) {
            $value = $Object[$Name]
            if ($null -eq $value) { return $Default }
            return $value
        }
        return $Default
    }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $Default }
    if ($null -eq $prop.Value) { return $Default }
    return $prop.Value
}

function Format-ProcessArg {
    param([string]$Value)
    if ($null -eq $Value -or $Value -eq '') { return '""' }
    if ($Value -notmatch '[\s"]') { return $Value }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return ('"' + $escaped + '"')
}

function Invoke-GitStdoutUtf8 {
    param([string]$Directory, [string[]]$GitArgs, [int]$TimeoutSeconds = 0)
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = 'git'
    $allArgs = @('-C', $Directory) + @($GitArgs)
    $info.Arguments = (@($allArgs | ForEach-Object { Format-ProcessArg -Value ([string]$_) }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $info.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $info
    try {
        $null = $proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if ($TimeoutSeconds -gt 0 -and -not $proc.WaitForExit($TimeoutSeconds * 1000)) {
            try { & taskkill.exe /F /T /PID $proc.Id 2>&1 | Out-Null } catch { }
            if (-not $proc.WaitForExit(5000)) { try { $proc.Kill() } catch { } }
            return [pscustomobject]@{ Code = 124; Output = ''; Error = ('git timed out after {0} s' -f $TimeoutSeconds) }
        }
        $proc.WaitForExit()
        $outDone = $outTask.Wait(5000)
        $errDone = $errTask.Wait(5000)
        if (-not $outDone -or -not $errDone) {
            return [pscustomobject]@{ Code = 124; Output = ''; Error = 'git output pipe did not close after process exit' }
        }
        return [pscustomobject]@{ Code = $proc.ExitCode; Output = $outTask.Result; Error = $errTask.Result.Trim() }
    } catch {
        return [pscustomobject]@{ Code = 127; Output = ''; Error = $_.Exception.Message }
    } finally {
        try { $proc.Dispose() } catch { }
    }
}

function Invoke-Git {
    param([string]$Directory, [string[]]$GitArgs, [int]$TimeoutSeconds = 0)
    $network = ($GitArgs -contains 'fetch' -or $GitArgs -contains 'ls-remote' -or
                $GitArgs -contains 'push' -or $GitArgs -contains 'pull')
    if ($network) {
        $limit = $TimeoutSeconds
        if ($limit -le 0) { $limit = [int](Get-Property $script:Config 'git_network_timeout_seconds' 120) }
        if ($limit -lt 5) { $limit = 5 }
        if ($limit -gt 600) { $limit = 600 }
        $result = Invoke-GitStdoutUtf8 -Directory $Directory -GitArgs $GitArgs -TimeoutSeconds $limit
        $output = [string]$result.Output
        if ($result.Code -ne 0 -and $result.Error) { $output = ($output + [Environment]::NewLine + $result.Error).Trim() }
        return [pscustomobject]@{ Code = $result.Code; Output = $output.Trim() }
    }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # Native git output can contain a long JSON string (prompts, base64).
        # Do not let PowerShell's host width wrap it into invalid JSON.
        $output = & git -C $Directory @GitArgs 2>&1 | Out-String -Width 32768
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    return [pscustomobject]@{ Code = $code; Output = $output.Trim() }
}

function Get-HubConfig {
    $candidates = @()
    if ($ConfigPath) { $candidates += $ConfigPath }
    $candidates += (Join-Path $script:HubRoot 'config\cgmd_hub.local.json')
    $candidates += (Join-Path $script:HubRoot 'config\cgmd_hub.json')
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return (Read-JsonFile -Path $candidate) }
    }
    return $null
}

function Get-HubConfigPath {
    $candidates = @()
    if ($ConfigPath) { $candidates += $ConfigPath }
    $candidates += (Join-Path $script:HubRoot 'config\cgmd_hub.local.json')
    $candidates += (Join-Path $script:HubRoot 'config\cgmd_hub.json')
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return (Join-Path $script:HubRoot 'config\cgmd_hub.local.json')
}

function Set-HubConfigValue {
    param([string]$Name, $Value)
    $path = Get-HubConfigPath
    $data = Read-JsonFile -Path $path
    $dict = [ordered]@{}
    if ($null -ne $data) {
        if ($data -is [System.Collections.IDictionary]) {
            foreach ($key in $data.Keys) { $dict[$key] = $data[$key] }
        } else {
            foreach ($prop in $data.PSObject.Properties) { $dict[$prop.Name] = $prop.Value }
        }
    }
    $dict[$Name] = $Value
    Write-JsonFile -Path $path -Data $dict
    return $path
}

function Resolve-FullPath {
    param([string]$Path)
    if (-not $Path) { return '' }
    try { return [System.IO.Path]::GetFullPath($Path) } catch { return $Path }
}

function Test-PathUnderRoot {
    param([string]$Path, [string]$Root)
    if (-not $Path -or -not $Root) { return $false }
    $full = (Resolve-FullPath -Path $Path).TrimEnd('\')
    $rootFull = (Resolve-FullPath -Path $Root).TrimEnd('\')
    if ($full.Equals($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    return $full.StartsWith(($rootFull + '\'), [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-CgmdRoot {
    param([string]$Name, [string]$Default)
    $value = [string](Get-Property $script:Config $Name '')
    if (-not $value) { $value = $Default }
    return (Resolve-FullPath -Path $value)
}

function ConvertTo-StdinText {
    param($Value)
    if ($null -eq $Value) { return '' }
    $lines = @()
    if ($Value -is [string]) {
        $lines = @(([string]$Value) -split "`r?`n")
    } else {
        foreach ($item in @($Value)) { $lines += [string]$item }
    }
    if ($lines.Count -eq 0) { return '' }
    foreach ($line in $lines) {
        foreach ($character in $line.ToCharArray()) {
            if ([int]$character -gt 127 -or [int]$character -eq 0) {
                throw 'stdin_text must contain printable ASCII only'
            }
        }
    }
    return (($lines -join [Environment]::NewLine) + [Environment]::NewLine)
}

# Other projects cannot push into this repo's mailbox: an Arena session token is
# scoped to the one repository the session belongs to (403 for every other repo).
# So the desk pulls *their* mailbox anonymously and answers into its own outbox.
# A peer is "owner/repo" or "owner/repo#ref" (default ref hub/mailbox).
function Get-PeerRepos {
    $value = Get-Property $script:Config 'peer_repos' @()
    $out = @()
    foreach ($item in @($value)) {
        $text = [string]$item
        if (-not $text) { continue }
        # PowerShell variables are case-insensitive: $ref would overwrite the
        # script-level $Ref (hub/mailbox) on the first owner/repo#branch.
        $peerRef = [string]$Ref
        $base = $text
        if ($text.Contains('#')) {
            $parts = $text.Split('#')
            $base = $parts[0]
            if ($parts.Count -gt 1 -and $parts[1]) { $peerRef = $parts[1] }
        }
        $url = $base
        if ($base -notmatch '^[a-zA-Z][a-zA-Z0-9+.-]*://' -and $base -match '^[^/]+/[^/]+$') {
            $url = 'https://github.com/' + $base + '.git'
        }
        $out += [pscustomobject]@{ Label = $text; Url = $url; Ref = $peerRef }
    }
    return $out
}

function Get-PeerTrackingName {
    param([string]$Value)
    $hash = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $hash.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Value.ToLowerInvariant()))
        return ([BitConverter]::ToString($bytes) -replace '-', '').Substring(0, 16).ToLowerInvariant()
    } finally { $hash.Dispose() }
}

function Get-PeerRemoteHeads {
    param([string]$Url, [int]$TimeoutSeconds = 30)
    $key = Get-PeerTrackingName -Value $Url
    if ($script:PeerRefCache.ContainsKey($key)) { return $script:PeerRefCache[$key] }
    $cacheSeconds = [int](Get-Property $script:Config 'peer_ref_cache_seconds' 180)
    if ($cacheSeconds -lt 0) { $cacheSeconds = 0 }
    $cached = $null
    $heads = @{}
    $oldAt = $null
    $disk = Read-JsonFile -Path $script:PeerRefCachePath
    $stored = Get-Property $disk $key $null
    if ($null -ne $stored) {
        $oldHeads = Get-Property $stored 'heads' $null
        if ($null -ne $oldHeads) {
            foreach ($prop in $oldHeads.PSObject.Properties) { $heads[[string]$prop.Name] = [string]$prop.Value }
        }
        $stamp = [string](Get-Property $stored 'at' '')
        if ($stamp) { try { $oldAt = [datetimeoffset]::Parse($stamp) } catch { } }
        if ($oldAt -and $heads.Count -gt 0 -and ([datetimeoffset]::Now - $oldAt).TotalSeconds -lt $cacheSeconds) {
            $cached = [pscustomobject]@{ heads = $heads; ok = $true; note = '' }
            $script:PeerRefCache[$key] = $cached
            return $cached
        }
    }
    $listed = Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('-c', 'credential.helper=', 'ls-remote', '--heads', $Url) -TimeoutSeconds $TimeoutSeconds
    if ($listed.Code -eq 0) {
        $heads = @{}
        foreach ($line in @($listed.Output -split "`r?`n")) {
            $match = [regex]::Match([string]$line, '^([0-9a-f]{40,64})\s+refs/heads/(.+)$')
            if ($match.Success) { $heads[$match.Groups[2].Value] = $match.Groups[1].Value }
        }
        $cached = [pscustomobject]@{ heads = $heads; ok = $true; note = '' }
        if ($heads.Count -gt 0) {
            $cache = [ordered]@{}
            if ($null -ne $disk) { foreach ($prop in $disk.PSObject.Properties) { $cache[[string]$prop.Name] = $prop.Value } }
            $cache[$key] = [ordered]@{ at = Get-BeijingStamp; heads = $heads }
            try { Write-JsonFile -Path $script:PeerRefCachePath -Data $cache } catch { }
        }
    } else {
        $cached = [pscustomobject]@{ heads = $heads; ok = $false; note = $listed.Error }
    }
    $script:PeerRefCache[$key] = $cached
    return $cached
}

function Get-PeerChangedRefs {
    param([string]$Url, [string[]]$Refs, [string]$Tracking)
    $remote = Get-PeerRemoteHeads -Url $Url
    $wanted = @()
    foreach ($branch in $Refs) {
        if (-not $remote.heads.ContainsKey($branch)) { continue }
        $local = Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('rev-parse', '--verify', ($Tracking + '/' + $branch))
        if ($local.Code -ne 0 -or $local.Output.Trim() -ne $remote.heads[$branch]) { $wanted += $branch }
    }
    return $wanted
}

function Fetch-PeerRef {
    param([string]$Url, [string]$PeerRef = '', [string[]]$WantedRefs = @(), [string]$Tracking,
          [int]$TimeoutSeconds = 120)
    $wanted = @($WantedRefs | Where-Object { $_ })
    if ($wanted.Count -eq 0 -and $PeerRef) { $wanted = @($PeerRef) }
    if ($wanted.Count -eq 0) { return [pscustomobject]@{ Code = 0; Output = '' } }
    $blobLimitKb = [int](Get-Property $script:Config 'peer_blob_limit_kb' 64)
    if ($blobLimitKb -lt 4) { $blobLimitKb = 4 }
    $lowSpeed = [int](Get-Property $script:Config 'peer_low_speed_seconds' 30)
    if ($lowSpeed -lt 5) { $lowSpeed = 5 }
    $previous = $env:GIT_TERMINAL_PROMPT
    $env:GIT_TERMINAL_PROMPT = '0'
    $clock = [Diagnostics.Stopwatch]::StartNew()
    try {
        $last = [pscustomobject]@{ Code = 0; Output = '' }
        for ($offset = 0; $offset -lt $wanted.Count; $offset += 40) {
            $end = [math]::Min($offset + 39, $wanted.Count - 1)
            $specs = @()
            foreach ($branch in @($wanted[$offset..$end])) {
                $specs += ('+refs/heads/{0}:{1}/{0}' -f $branch, $Tracking)
            }
            $baseOpts = @('-c', 'http.lowSpeedLimit=1024', '-c', ('http.lowSpeedTime=' + $lowSpeed))
            $attempts = @()
            $attempts += ,($baseOpts + @('-c', 'credential.helper=', 'fetch', '--quiet', '--no-tags', '--depth', '1', ('--filter=blob:limit=' + $blobLimitKb + 'k'), $Url) + $specs)
            $attempts += ,($baseOpts + @('-c', 'credential.helper=', 'fetch', '--quiet', '--no-tags', '--depth', '1', $Url) + $specs)
            $attempts += ,($baseOpts + @('fetch', '--quiet', '--no-tags', '--depth', '1', ('--filter=blob:limit=' + $blobLimitKb + 'k'), $Url) + $specs)
            $attempts += ,($baseOpts + @('fetch', '--quiet', '--no-tags', '--depth', '1', $Url) + $specs)
            $last = $null
            foreach ($attempt in $attempts) {
                $left = [int]($TimeoutSeconds - $clock.Elapsed.TotalSeconds)
                if ($left -le 0) { return [pscustomobject]@{ Code = 124; Output = 'peer fetch budget exhausted' } }
                $last = Invoke-Git -Directory $RepoPath -GitArgs $attempt -TimeoutSeconds $left
                if ($last.Code -eq 0 -or $last.Code -eq 124) { break }
            }
            if ($null -eq $last -or $last.Code -ne 0) { return $last }
        }
        return $last
    } finally {
        $env:GIT_TERMINAL_PROMPT = $previous
    }
}

function Get-PeerRefs {
    # A peer is "owner/repo" or "owner/repo#ref".  Besides its configured ref the
    # desk also scans every arena/* branch of that repository: an Arena session
    # can only push to the branch its own session owns, so a session that cannot
    # use hub/mailbox still gets served by queueing on its arena/<id> branch.
    # The remote listing is unfiltered once per URL; refs/heads/arena/* is then
    # selected locally from the cached heads, alongside the configured ref.
    param($Peer)
    $refs = @()
    $configured = [string]$Peer.Ref
    if ($configured) { $refs += $configured }
    try {
        $heads = Get-PeerRemoteHeads -Url $Peer.Url -TimeoutSeconds 30
        $arenaPattern = 'refs/heads/arena/*'
        foreach ($name in @($heads.heads.Keys | Where-Object { ('refs/heads/' + $_) -like $arenaPattern } | Sort-Object)) {
            if ($refs -notcontains $name) { $refs += $name }
        }
    } catch { }
    return $refs
}

function Receive-PeerRefJobs {
    # Claim (at most $Budget) requests from one peer branch and publish the
    # answers onto our own mailbox outbox, so the caller reads them by job id.
    param([string]$Url, [string]$PeerRef, [string]$Label, [string]$Tracking,
          [int]$Budget = 1, $Ledger = $null, [string]$OutboxDir)

    $result = [ordered]@{ ran = 0; status = 'skipped'; note = ''; empty = $false; waiting = $false }
    $remote = Get-PeerRemoteHeads -Url $Url
    if (-not $remote.heads.ContainsKey($PeerRef)) {
        if (-not $remote.ok) {
            $result.status = 'unreachable'
            $result.note = [string]$remote.note
        } else {
            $result.status = 'waiting'
            $result.note = 'branch not published yet'
            $result.waiting = $true
        }
        return $result
    }
    $refPath = $Tracking + '/' + $PeerRef
    $local = Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('rev-parse', '--verify', $refPath)
    if ($local.Code -ne 0 -or $local.Output.Trim() -ne $remote.heads[$PeerRef]) {
        $fetch = Fetch-PeerRef -Url $Url -PeerRef $PeerRef -Tracking $Tracking -TimeoutSeconds 30
        if ($fetch.Code -ne 0) {
            $result.status = 'unreachable'
            $result.note = ([string]$fetch.Output).Trim()
            return $result
        }
    }
    $tree = Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('ls-tree', '-r', '--name-only', $refPath, 'inbox/') -TimeoutSeconds 30
    $names = @()
    if ($tree.Code -eq 0 -and $tree.Output) {
        $names = @(($tree.Output -split "`r?`n") | Where-Object { $_ -match '^inbox/.+\.json$' } | Sort-Object)
    }
    if ($names.Count -eq 0) {
        $result.status = 'empty'
        $result.empty = $true
        return $result
    }
    foreach ($name in $names) {
        if ($result.ran -ge $Budget) { break }
        $jobId = [System.IO.Path]::GetFileNameWithoutExtension($name)
        $answerPath = Join-Path $OutboxDir ($jobId + '.json')
        if (Test-Path -LiteralPath $answerPath) { continue }
        if ($null -ne $Ledger -and $Ledger.Contains($jobId)) { continue }
        $blobTimeout = [int](Get-Property $script:Config 'peer_blob_timeout_seconds' 60)
        if ($blobTimeout -lt 5) { $blobTimeout = 5 }
        $raw = Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('show', ($refPath + ':' + $name)) -TimeoutSeconds $blobTimeout
        if ($raw.Code -ne 0) {
            $result.note = ('could not read {0}: {1}' -f $name, $raw.Error)
            Write-Log ('peer {0} [{1}] {2}' -f $Label, $PeerRef, $result.note) 'WARN'
            continue
        }
        $request = $null
        try { $request = $raw.Output | ConvertFrom-Json } catch { $request = $null }
        $started = Get-Date
        $outcome = $null
        try {
            if ($null -eq $request) {
                $outcome = [ordered]@{ status = 'error'; summary = 'peer request JSON could not be parsed' }
            } else {
                $outcome = Invoke-Job -Request $request
            }
        } catch {
            $outcome = [ordered]@{ status = 'error'; summary = ('peer job crashed: ' + $_.Exception.Message) }
        }
        $finished = Get-Date
        $script:PeerJobSeconds += ($finished - $started).TotalSeconds
        $answer = [ordered]@{
            schema       = 'cgmd.mailbox.result.v1'
            id           = $jobId
            kind         = [string](Get-Property $request 'kind' 'unknown')
            status       = [string](Get-Property $outcome 'status' 'error')
            summary      = [string](Get-Property $outcome 'summary' '')
            detail       = Get-Property $outcome 'detail' $null
            logs_tail    = @(Get-Property $outcome 'logs_tail' @())
            note         = [string](Get-Property $request 'note' '')
            requested_by = [string](Get-Property $request 'from' 'peer')
            peer         = $Label
            worker       = $env:COMPUTERNAME
            started_at   = $started.ToUniversalTime().AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
            finished_at  = $finished.ToUniversalTime().AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
            seconds      = [math]::Round(($finished - $started).TotalSeconds, 2)
        }
        Write-JsonFile -Path $answerPath -Data $answer
        $script:PeerAnswers += $answer
        $result.ran = $result.ran + 1
        Write-Log ('peer {0} [{1}] job {2} ({3}) -> {4}: {5}' -f $Label, $PeerRef, $jobId,
            $answer['kind'], $answer['status'], $answer['summary'])
        if ($null -ne $Ledger) {
            $Ledger[$jobId] = [ordered]@{ kind = $answer['kind']; status = $answer['status'];
                                          finished_at = $answer['finished_at']; summary = $answer['summary'] }
        }
    }
    if ($result.ran -gt 0) { $result.status = 'ran' }
    return $result
}

function Invoke-PeerCycle {
    param([int]$Budget = 1, $Ledger = $null)
    $script:PeerAnswers = @()
    $script:PeerJobSeconds = 0.0
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $peerBudget = [int](Get-Property $script:Config 'peer_budget_seconds' 120)
    if ($peerBudget -lt 15) { $peerBudget = 15 }
    $peers = @(Get-PeerRepos)
    if ($peers.Count -eq 0) { return @() }
    $outboxDir = Join-Path $script:Worktree 'outbox'
    if (-not (Test-Path -LiteralPath $outboxDir)) {
        New-Item -ItemType Directory -Path $outboxDir -Force | Out-Null
    }
    # Always starting at refs[0] lets a busy early branch starve every later
    # Arena session.  Persist a per-peer cursor and rotate the scan order.  A
    # short bounded burst keeps a real batch moving, then forces rotation; the
    # one-job budget stays unchanged and no branch can monopolise the desk.
    $cursorDoc = Read-JsonFile -Path $script:PeerCursorPath
    $cursors = @{}
    if ($null -ne $cursorDoc) {
        foreach ($property in $cursorDoc.PSObject.Properties) {
            $cursors[[string]$property.Name] = $property.Value
        }
    }
    foreach ($peer in $peers) {
        if (($clock.Elapsed.TotalSeconds - $script:PeerJobSeconds) -ge $peerBudget) { break }
        $label = [string]$peer.Label
        $entry = [ordered]@{ peer = $label; status = 'skipped'; ran = 0; note = ''; refs = @() }
        $remaining = $Budget - $entry.ran
        if ($remaining -le 0) {
            $script:PeerInfo += $entry
            continue
        }
        $refs = @(Get-PeerRefs -Peer $peer)
        $entry['refs'] = @($refs)
        $tracking = 'refs/remotes/cgmd-peer-' + (Get-PeerTrackingName -Value $peer.Url)
        $wanted = @(Get-PeerChangedRefs -Url $peer.Url -Refs $refs -Tracking $tracking)
        $left = [int]($peerBudget - ($clock.Elapsed.TotalSeconds - $script:PeerJobSeconds))
        if ($wanted.Count -gt 0 -and $left -gt 0) {
            $fetch = Fetch-PeerRef -Url $peer.Url -WantedRefs $wanted -Tracking $tracking -TimeoutSeconds $left
            if ($fetch.Code -ne 0) { Write-Log ('peer {0} fetch failed: {1}' -f $label, $fetch.Output) 'WARN' }
        }
        $statuses = @()
        $notes = @()
        try {
            $start = 0
            $burst = 0
            if ($refs.Count -gt 0) {
                $cursorValue = 0
                if ($cursors.ContainsKey($label)) {
                    $cursorRaw = $cursors[$label]
                    if ($cursorRaw -is [System.Management.Automation.PSCustomObject]) {
                        $cursorValue = [int](Get-Property $cursorRaw 'cursor' 0)
                        $burst = [int](Get-Property $cursorRaw 'burst' 0)
                    } else {
                        $cursorValue = [int]$cursorRaw
                    }
                }
                $start = $cursorValue % $refs.Count
                if ($start -lt 0) { $start = 0 }
            }
            $scanRefs = @()
            if ($refs.Count -gt 0) {
                $scanRefs = @($refs[$start..($refs.Count - 1)])
                if ($start -gt 0) { $scanRefs += @($refs[0..($start - 1)]) }
            }
            $nextCursor = $start
            $nextBurst = $burst
            $position = 0
            foreach ($ref in $scanRefs) {
                if ($entry.ran -ge $Budget) { break }
                if (($clock.Elapsed.TotalSeconds - $script:PeerJobSeconds) -ge $peerBudget) { break }
                $position++
                # Tracking is stable per URL and branch, not cursor position.
                $outcome = Receive-PeerRefJobs -Url $peer.Url -PeerRef $ref -Label $label `
                    -Tracking $tracking -Budget ($Budget - $entry.ran) -Ledger $Ledger -OutboxDir $outboxDir
                $entry.ran = $entry.ran + [int]$outcome.ran
                $statuses += [string]$outcome.status
                if ($outcome.note) {
                    $note = [string]$outcome.note
                    if ($note.Length -gt 160) { $note = $note.Substring(0, 160) }
                    $notes += ($ref + ': ' + $note)
                }
                if ($outcome.ran -gt 0 -and $refs.Count -gt 0) {
                    if ($burst -lt $script:PeerBurstLimit) {
                        $nextCursor = $start
                        $nextBurst = $burst + 1
                    } else {
                        $nextCursor = ($start + $position) % $refs.Count
                        $nextBurst = 0
                    }
                }
            }
            if ($refs.Count -gt 0) {
                if ($entry.ran -eq 0) {
                    $nextCursor = ($start + 1) % $refs.Count
                    $nextBurst = 0
                }
                $cursors[$label] = [ordered]@{ cursor = $nextCursor; burst = $nextBurst }
            }
            if ($entry.ran -gt 0) {
                $entry.status = 'ran'
            } elseif ($statuses -contains 'unreachable') {
                $entry.status = 'unreachable'
                Write-Log ('peer {0} unreachable: {1}' -f $label, ($notes -join ' | ')) 'WARN'
            } elseif ($statuses -contains 'waiting') {
                $entry.status = 'waiting'
            } elseif ($statuses -contains 'empty') {
                $entry.status = 'empty'
            } else {
                $entry.status = 'idle'
            }
            $entry.note = ($notes -join ' | ')
            if (-not $entry.note) {
                $entry.note = ('{0} branch(es) scanned' -f @($refs).Count)
            }
        } catch {
            $entry.status = 'error'
            $entry.note = $_.Exception.Message
            Write-Log ('peer {0} cycle failed: {1}' -f $label, $_.Exception.Message) 'WARN'
        }
        $script:PeerInfo += $entry
    }
    $cursorOut = [ordered]@{}
    foreach ($key in ($cursors.Keys | Sort-Object)) { $cursorOut[$key] = $cursors[$key] }
    try { Write-JsonFile -Path $script:PeerCursorPath -Data $cursorOut } catch { }
    return @($script:PeerAnswers)
}

function Invoke-Captured {
    param([string]$CommandLine, [string]$OutFile = '', [int]$TimeoutSeconds = 600, [string]$WorkingDirectory = '',
          [string]$StdinText = '')
    if (-not $OutFile) {
        $OutFile = Join-Path $script:StateDir ('mailbox-{0}.log' -f ([guid]::NewGuid().ToString('N').Substring(0, 8)))
    }
    $cmdFile = [System.IO.Path]::ChangeExtension($OutFile, '.cmd')
    $effectiveCommand = $CommandLine
    if ($StdinText) {
        $stdinFile = [System.IO.Path]::ChangeExtension($OutFile, '.stdin')
        [System.IO.File]::WriteAllText($stdinFile, $StdinText, [System.Text.Encoding]::ASCII)
        $effectiveCommand = $CommandLine + ' < "' + $stdinFile + '"'
    }
    $body = '@echo off' + [Environment]::NewLine + $effectiveCommand + ' > "' + $OutFile + '" 2>&1' + [Environment]::NewLine +
            ('echo CGMD_EXIT_CODE=%ERRORLEVEL% >> "' + $OutFile + '"')
    [System.IO.File]::WriteAllText($cmdFile, $body, [System.Text.Encoding]::ASCII)
    $working = $WorkingDirectory
    if (-not $working) { $working = $script:StateDir }
    $proc = Start-Process -FilePath $env:ComSpec -ArgumentList ('/d /c "{0}"' -f $cmdFile) `
        -NoNewWindow -PassThru -WorkingDirectory $working
    if (-not $proc.WaitForExit($TimeoutSeconds * 1000)) {
        & taskkill.exe /F /T /PID $proc.Id 2>&1 | Out-Null
        return 124
    }
    $text = ''
    try { $text = [System.IO.File]::ReadAllText($OutFile, [System.Text.Encoding]::UTF8) } catch { }
    $match = [regex]::Match($text, 'CGMD_EXIT_CODE=(-?\d+)')
    $code = 0
    if ($match.Success) { $code = [int]$match.Groups[1].Value }
    elseif ($text -match 'Fatal error|error:') { $code = 1 }
    return $code
}

function Get-Tail {
    param([string]$Path, [int]$Count = 20)
    if (-not (Test-Path -LiteralPath $Path)) { return @() }
    try {
        return @([System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8) |
                 Where-Object { $_ -ne '' } | Select-Object -Last $Count)
    } catch {
        return @()
    }
}

# ---------------------------------------------------------------------------
# the mailbox worktree (a real checkout of the mailbox branch, so the same
# UTF-8 helpers as the rest of the hub can be used)
# ---------------------------------------------------------------------------
function Initialize-Mailbox {
    $fetch = Invoke-Git -Directory $RepoPath -GitArgs @('fetch', '--quiet', '--no-tags', 'origin',
        ('+refs/heads/{0}:refs/remotes/origin/{0}' -f $Ref))
    if ($fetch.Code -ne 0) {
        if (-not (Test-Path -LiteralPath (Join-Path $script:Worktree '.git'))) {
            $script:InitNote = 'branch does not exist'
            Write-Log ('mailbox branch {0} does not exist yet, nothing to do' -f $Ref)
            return $false
        }
        $script:InitNote = ('fetch failed: ' + $fetch.Output)
        Write-Log ('mailbox fetch failed: ' + $fetch.Output) 'WARN'
        return $false
    }
    $tracking = 'origin/' + $Ref
    if (Test-Path -LiteralPath (Join-Path $script:Worktree '.git')) {
        $null = Invoke-Git -Directory $script:Worktree -GitArgs @('fetch', '--quiet', '--no-tags', 'origin',
            ('+refs/heads/{0}:refs/remotes/origin/{0}' -f $Ref))
        $reset = Invoke-Git -Directory $script:Worktree -GitArgs @('reset', '--hard', '--quiet', $tracking)
        if ($reset.Code -ne 0) {
            Write-Log ('mailbox worktree reset failed: ' + $reset.Output) 'WARN'
        }
        return $true
    }
    if (Test-Path -LiteralPath $script:Worktree) {
        Remove-Item -LiteralPath $script:Worktree -Recurse -Force -ErrorAction SilentlyContinue
    }
    # A half-finished earlier attempt leaves a registration behind and every
    # later add then fails with "missing but already registered worktree".
    $null = Invoke-Git -Directory $RepoPath -GitArgs @('worktree', 'remove', '--force', $script:Worktree)
    $null = Invoke-Git -Directory $RepoPath -GitArgs @('worktree', 'prune')
    $add = Invoke-Git -Directory $RepoPath -GitArgs @('worktree', 'add', '--force', '-B', 'hub-mailbox',
        $script:Worktree, $tracking)
    if ($add.Code -ne 0) {
        $script:InitNote = ('worktree add failed: ' + $add.Output)
        Write-Log ('mailbox worktree add failed: ' + $add.Output) 'ERROR'
        return $false
    }
    Write-Log ('mailbox worktree ready at ' + $script:Worktree)
    return $true
}

function New-MailboxBranch {
    param([switch]$Force)
    # Nobody has queued anything yet, so open the queue ourselves.  Without
    # this the branch only appears after the first client, and a client that
    # cannot push (read-only token, CI, a phone) could never start.
    $readme = @(
        '# CGMD mailbox',
        '',
        'Queue work for the workstation from any session, branch or machine:',
        '',
        '    python3 -m core.hub_mailbox run --kind smoke --timeout 1800',
        '',
        '* inbox/<id>.json   request  (cgmd.mailbox.request.v1)',
        '* outbox/<id>.json  result   (cgmd.mailbox.result.v1)',
        '',
        'The desk claims at most mailbox_jobs_per_poll jobs per cycle (60 s),',
        'answers them here and never touches the caller branch.',
        ''
    ) -join [Environment]::NewLine
    $temp = Join-Path $script:StateDir 'mailbox-README.md'
    [System.IO.File]::WriteAllText($temp, $readme, (New-Object System.Text.UTF8Encoding($false)))
    $blob = (Invoke-Git -Directory $RepoPath -GitArgs @('hash-object', '-w', $temp)).Output
    if (-not $blob) { return $false }
    # mktree is fed from a file with LF endings: piping a string through
    # PowerShell 5.1 appends CR and produced a file literally called
    # "README.md`r" the first time this ran.
    $entryFile = Join-Path $script:StateDir 'mailbox-mktree.txt'
    $entry = '100644 blob ' + $blob + "`tREADME.md`n"
    [System.IO.File]::WriteAllText($entryFile, $entry, (New-Object System.Text.ASCIIEncoding))
    $treeOut = Join-Path $script:StateDir 'mailbox-mktree.out'
    $cmd = 'git -C "' + $RepoPath + '" mktree < "' + $entryFile + '"'
    $null = Invoke-Captured -CommandLine $cmd -OutFile $treeOut -TimeoutSeconds 60
    $tree = ''
    try {
        $lines = @([System.IO.File]::ReadAllLines($treeOut, [System.Text.Encoding]::UTF8))
        if ($lines.Count -gt 0) { $tree = $lines[0].Trim() }
    } catch { }
    if (-not $tree -or $tree.Length -lt 8) { Write-Log ('mktree failed: ' + $tree) 'WARN'; return $false }
    $commit = (Invoke-Git -Directory $RepoPath -GitArgs @('-c', 'user.name=CGMD-Desk',
        '-c', 'user.email=hukeying85-ux@users.noreply.github.com',
        'commit-tree', $tree, '-m', 'mailbox: open the queue')).Output
    if (-not $commit) { return $false }
    $pushArgs = @('push', '--quiet')
    if ($Force) { $pushArgs += '--force' }
    $pushArgs += @('origin', ($commit + ':refs/heads/' + $Ref))
    $push = Invoke-Git -Directory $RepoPath -GitArgs $pushArgs
    if ($push.Code -ne 0) {
        $script:InitNote = 'branch push failed: ' + $push.Output
        Write-Log ('mailbox branch creation failed: ' + $push.Output) 'WARN'
        return $false
    }
    Write-Log ('created the mailbox branch ' + $Ref + ' (' + $commit.Substring(0, 8) + ')')
    return $true
}

function Get-MailboxBranchExists {
    $remote = Invoke-Git -Directory $RepoPath -GitArgs @('ls-remote', '--heads', 'origin', $Ref)
    if ($remote.Code -ne 0) { return $false }
    return ($remote.Output -match [regex]::Escape('refs/heads/' + $Ref))
}

function Add-SelfTestRequest {
    # Weekly proof that the bus works end to end on this machine, with nobody
    # asking for it: queue a ping from the desk itself and let the normal path
    # answer it.
    $marker = Join-Path $script:StateDir 'mailbox-selftest.json'
    $previous = Read-JsonFile -Path $marker
    if ($null -ne $previous) {
        $stamp = [string](Get-Property $previous 'last_at' '')
        if ($stamp) {
            try {
                if (([datetimeoffset]::Now - [datetimeoffset]::Parse($stamp)).TotalDays -lt 7) { return $false }
            } catch { }
        }
    }
    $inbox = Join-Path $script:Worktree 'inbox'
    if (-not (Test-Path -LiteralPath $inbox)) { New-Item -ItemType Directory -Path $inbox -Force | Out-Null }
    $jobId = 'selftest-' + (Get-Date -Format 'yyyyMMddTHHmmss')
    $request = [ordered]@{
        schema     = 'cgmd.mailbox.request.v1'
        id         = $jobId
        kind       = 'ping'
        args       = [ordered]@{ selftest = $true }
        note       = 'weekly self test of the mailbox bus'
        from       = 'desk-self-test'
        host       = $env:COMPUTERNAME
        created_at = Get-BeijingStamp
        timeout_s  = 120
    }
    Write-JsonFile -Path (Join-Path $inbox ($jobId + '.json')) -Data $request
    Write-JsonFile -Path $marker -Data ([ordered]@{ last_at = Get-BeijingStamp; last_id = $jobId })
    Write-Log ('queued a mailbox self test: ' + $jobId)
    return $true
}

function Repair-MailboxLayout {
    # First run created a file called "README.md`r" (see New-MailboxBranch), and
    # an empty queue needs an inbox/ and outbox/ directory to exist.  Both are
    # repaired here instead of asking a human to clean up.
    $changed = $false
    $bad = @(Get-ChildItem -LiteralPath $script:Worktree -Recurse -File -ErrorAction SilentlyContinue |
             Where-Object { $_.Name -match "`r" })
    foreach ($item in $bad) {
        try {
            Remove-Item -LiteralPath $item.FullName -Force
            Write-Log ('repaired mailbox: removed a file with an embedded CR in its name') 'WARN'
            $changed = $true
        } catch { }
    }
    $readme = Join-Path $script:Worktree 'README.md'
    if (-not (Test-Path -LiteralPath $readme)) {
        $text = @(
            '# CGMD mailbox',
            '',
            'Queue work for the workstation from any session, branch or machine:',
            '',
            '    python3 -m core.hub_mailbox run --kind smoke --timeout 1800',
            '',
            '* inbox/<id>.json   request  (cgmd.mailbox.request.v1)',
            '* outbox/<id>.json  result   (cgmd.mailbox.result.v1)',
            ''
        ) -join [Environment]::NewLine
        [System.IO.File]::WriteAllText($readme, $text, (New-Object System.Text.UTF8Encoding($false)))
        $changed = $true
    }
    return $changed
}

function Publish-MailboxChanges {
    param([string]$Message)
    $add = Invoke-Git -Directory $script:Worktree -GitArgs @('add', '-A')
    if ($add.Code -ne 0) { Write-Log ('mailbox add failed: ' + $add.Output) 'WARN' }
    $commit = Invoke-Git -Directory $script:Worktree -GitArgs @('-c', 'user.name=CGMD-Desk',
        '-c', 'user.email=hukeying85-ux@users.noreply.github.com',
        'commit', '--quiet', '-m', $Message)
    if ($commit.Code -ne 0) {
        if ($commit.Output -match 'nothing to commit') { return $true }
        Write-Log ('mailbox commit failed: ' + $commit.Output) 'WARN'
        return $false
    }
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $push = Invoke-Git -Directory $script:Worktree -GitArgs @('push', '--quiet', 'origin', ('HEAD:refs/heads/' + $Ref))
        if ($push.Code -eq 0) { return $true }
        Write-Log ('mailbox push rejected (attempt {0}): {1}' -f $attempt, $push.Output) 'WARN'
        $null = Invoke-Git -Directory $script:Worktree -GitArgs @('fetch', '--quiet', '--no-tags', 'origin',
            ('+refs/heads/{0}:refs/remotes/origin/{0}' -f $Ref))
        $rebase = Invoke-Git -Directory $script:Worktree -GitArgs @('pull', '--rebase', '--autostash', '--quiet',
            'origin', $Ref)
        if ($rebase.Code -ne 0) {
            Write-Log ('mailbox rebase failed: ' + $rebase.Output) 'WARN'
            $null = Invoke-Git -Directory $script:Worktree -GitArgs @('rebase', '--abort')
            $null = Invoke-Git -Directory $script:Worktree -GitArgs @('reset', '--hard', '--quiet', ('origin/' + $Ref))
            return $false
        }
    }
    return $false
}

# ---------------------------------------------------------------------------
# job kinds
# ---------------------------------------------------------------------------
function Get-GmxBinary {
    foreach ($name in @('gmx.exe', 'gmx')) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if ($null -ne $found) { return $found.Source }
    }
    return $null
}

function Get-QuickInventory {
    $gmx = Get-GmxBinary
    $version = $null
    if ($gmx) {
        $out = Join-Path $script:StateDir 'mailbox-gmx-version.txt'
        $null = Invoke-Captured -CommandLine ('"' + $gmx + '" --version') -OutFile $out -TimeoutSeconds 60
        $text = ''
        try { $text = [System.IO.File]::ReadAllText($out, [System.Text.Encoding]::UTF8) } catch { }
        $match = [regex]::Match($text, 'GROMACS version:\s*(\S+)')
        if ($match.Success) { $version = $match.Groups[1].Value }
    }
    $gpus = @()
    $smi = Get-Command 'nvidia-smi' -ErrorAction SilentlyContinue
    if ($smi) {
        try {
            $lines = & $smi.Source '--query-gpu=name,driver_version,memory.total' '--format=csv,noheader'
            foreach ($line in @($lines)) {
                if ($line -and $line.Trim()) { $gpus += $line.Trim() }
            }
        } catch { }
    }
    $lan = @()
    try {
        foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            if ($nic.OperationalStatus -ne 'Up') { continue }
            foreach ($info in $nic.GetIPProperties().UnicastAddresses) {
                if ($info.Address.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { continue }
                if ([System.Net.IPAddress]::IsLoopback($info.Address)) { continue }
                if ($info.Address.GetAddressBytes()[0] -in @(169)) { continue }
                $lan += $info.Address.ToString()
            }
        }
    } catch { }
    return [ordered]@{
        host        = $env:COMPUTERNAME
        user        = $env:USERNAME
        gmx         = $gmx
        version     = $version
        gpus        = $gpus
        cpus        = [Environment]::ProcessorCount
        lan         = $lan
        bridge_port = [int](Get-Property $script:Config 'bridge_port' 8765)
        bridge_hint = 'python3 -m core.desk_bridge ping --host <lan address above>'
    }
}

function Invoke-JobPing {
    $inventory = Get-QuickInventory
    $inventory['time'] = Get-BeijingStamp
    $inventory['ready'] = [bool]$inventory['gmx']
    return [ordered]@{
        status  = 'ok'
        summary = ('{0} alive, gmx {1}, {2} gpu(s)' -f $env:COMPUTERNAME, $inventory['version'], @($inventory['gpus']).Count)
        detail  = $inventory
    }
}

function Invoke-JobSelfcheck {
    $script = Join-Path $script:ScriptDir 'Test-CgmdHub.ps1'
    if (-not (Test-Path -LiteralPath $script)) {
        return [ordered]@{ status = 'unsupported'; summary = 'Test-CgmdHub.ps1 is missing' }
    }
    $out = Join-Path $script:StateDir 'mailbox-selfcheck.log'
    $line = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $script + '" -Quiet'
    if ($RepoPath) { $line += ' -RepoPath "' + $RepoPath + '"' }
    if ($Branch) { $line += ' -Branch "' + $Branch + '"' }
    $code = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds ([math]::Min($MaxJobSeconds, 900))
    $report = Read-JsonFile -Path (Join-Path $RepoPath 'results\status\desktop_selfcheck.json')
    $summary = 'selfcheck exit ' + $code
    if ($null -ne $report) {
        $summary = ('selfcheck: {0} pass / {1} warn / {2} fail' -f
            (Get-Property (Get-Property $report 'summary' $null) 'passed' 0),
            (Get-Property (Get-Property $report 'summary' $null) 'warnings' 0),
            (Get-Property (Get-Property $report 'summary' $null) 'failed' 0))
    }
    return [ordered]@{
        status  = $(if ($code -eq 0) { 'ok' } else { 'fail' })
        summary = $summary
        detail  = [ordered]@{ exit_code = $code; report = $report }
        logs_tail = @(Get-Tail -Path $out -Count 25)
    }
}

function Invoke-JobSync {
    param($JobArgs)
    $script = Join-Path $script:ScriptDir 'Sync-Desktop.ps1'
    if (-not (Test-Path -LiteralPath $script)) {
        return [ordered]@{ status = 'unsupported'; summary = 'Sync-Desktop.ps1 is missing' }
    }
    $out = Join-Path $script:StateDir 'mailbox-sync.log'
    $line = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $script + '" -Quiet'
    if ($RepoPath) { $line += ' -RepoPath "' + $RepoPath + '"' }
    if ($Branch) { $line += ' -Branch "' + $Branch + '"' }
    # args.desk=true redeploys the Arena Desk panel itself (needed whenever the
    # panel's own html/js/css change, not just the hub scripts).
    if ([bool](Get-Property $JobArgs 'desk' $false)) { $line += ' -Desk -Force' }
    $code = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds ([math]::Min($MaxJobSeconds, 900))

    # A redeployed panel keeps running the *old* python if the process is not
    # restarted, which is how a fixed server.py kept answering 404 on /mobile.
    $restarted = $false
    if ([bool](Get-Property $JobArgs 'desk' $false)) {
        $restarted = Restart-Panel -DeskRoot ([string](Get-Property $script:Config 'desk_root' 'C:\0apps\ArenaDesk'))
    }
    $summary = 'sync exit ' + $code
    if ([bool](Get-Property $JobArgs 'desk' $false)) {
        $summary += $(if ($restarted) { ' | panel restarted' } else { ' | panel restart failed' })
    }
    return [ordered]@{
        status    = $(if ($code -eq 0 -or $code -eq 6) { 'ok' } else { 'fail' })
        summary   = $summary
        detail    = [ordered]@{ exit_code = $code; panel_restarted = $restarted }
        logs_tail = @(Get-Tail -Path $out -Count 25)
    }
}

function Test-PanelPort {
    param([int]$Port = 18765)
    try {
        $probe = Invoke-WebRequest -Uri ('http://127.0.0.1:' + $Port + '/api/state') -TimeoutSec 5 -UseBasicParsing -ErrorAction Stop
        return ($probe.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Wait-PanelPort {
    param([int]$Port = 18765, [int]$Attempts = 12, [int]$SleepSeconds = 3)
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        Start-Sleep -Seconds $SleepSeconds
        if (Test-PanelPort -Port $Port) { return $true }
    }
    return $false
}

function Restart-Panel {
    # Stop the panel process and bring it back, so the newly deployed
    # server.py / app.js are actually loaded.  Four ways in, because the desk has
    # been seen with the task missing, the launcher missing, and the panel
    # listening on nothing at all - and "panel DOWN" with no reason recorded is
    # exactly what made this unfixable from a phone.  Every attempt is kept in
    # $script:PanelAttempts and reported in the receipt.
    param([string]$DeskRoot, [int]$Port = 18765)
    $script:PanelAttempts = @()
    if (Test-PanelPort -Port $Port) {
        $script:PanelAttempts += 'already listening on ' + $Port
        return $true
    }
    try {
        $null = Invoke-Captured -CommandLine 'taskkill /F /IM ArenaDesk.exe /T' -TimeoutSeconds 60
        $script:PanelAttempts += 'stopped any ArenaDesk.exe'
        $pythons = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
                     Where-Object { $_.CommandLine -match 'server\.py' -and $_.CommandLine -match 'ArenaDesk' })
        foreach ($proc in $pythons) {
            try { Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue } catch { }
        }
        if ($pythons.Count -gt 0) { $script:PanelAttempts += ('stopped ' + $pythons.Count + ' panel python process(es)') }
        Start-Sleep -Seconds 2

        # 1. the scheduled task that owns the panel
        $task = Get-ScheduledTask -TaskName 'arena-desk-panel' -TaskPath '\' -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            try {
                Start-ScheduledTask -TaskName 'arena-desk-panel' -TaskPath '\' -ErrorAction Stop
                $script:PanelAttempts += 'arena-desk-panel started'
            } catch {
                $script:PanelAttempts += ('arena-desk-panel start failed: ' + $_.Exception.Message)
            }
            if (Wait-PanelPort -Port $Port) { return $true }
        } else {
            $script:PanelAttempts += 'arena-desk-panel task missing'
        }

        # 2. the launcher the desk ships with
        $launcher = Join-Path $script:ScriptDir '..\..\..\code\panel\launch_panel.ps1'
        if (Test-Path -LiteralPath $launcher) {
            $null = Invoke-Captured -CommandLine ('powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $launcher + '"') -TimeoutSeconds 90
            $script:PanelAttempts += 'launch_panel.ps1 run'
            if (Wait-PanelPort -Port $Port) { return $true }
        } else {
            $script:PanelAttempts += 'launch_panel.ps1 missing'
        }

        # 3. last resort: the server module itself, from the desk root
        $server = $null
        foreach ($root in @($DeskRoot, (Join-Path $script:ScriptDir '..\..\..\code\panel'))) {
            if ($root -and (Test-Path -LiteralPath (Join-Path $root 'server.py'))) { $server = Join-Path $root 'server.py'; break }
        }
        if ($server) {
            $python = 'pythonw.exe'
            $found = Get-Command $python -ErrorAction SilentlyContinue
            if ($null -eq $found) { $python = 'python.exe' }
            $out = Join-Path $script:StateDir 'panel-direct.log'
            $null = Invoke-Captured -CommandLine ('start "" /B "' + $python + '" "' + $server + '" --port ' + $Port) -OutFile $out -TimeoutSeconds 30
            $script:PanelAttempts += ('direct ' + $python + ' server.py --port ' + $Port)
            if (Wait-PanelPort -Port $Port -Attempts 8) { return $true }
        } else {
            $script:PanelAttempts += 'server.py not found in the desk root or code\panel'
        }

        # 4. say what is listening, so "DOWN" is never a bare word again
        try {
            $sockets = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
                         Where-Object { $_.LocalPort -in @(18765, 8765) } |
                         ForEach-Object { [string]$_.LocalAddress + ':' + [string]$_.LocalPort })
            if ($sockets.Count) { $script:PanelAttempts += ('listening: ' + ($sockets -join ', ')) }
            else { $script:PanelAttempts += 'nothing listening on 18765 or 8765' }
        } catch {
            $script:PanelAttempts += 'could not enumerate listeners'
        }
        Write-Log ('panel did not come back on ' + $Port + ': ' + ($script:PanelAttempts -join ' | ')) 'WARN'
        return $false
    } catch {
        $script:PanelAttempts += ('exception: ' + $_.Exception.Message)
        Write-Log ('panel restart failed: ' + $_.Exception.Message) 'WARN'
        return $false
    }
}

function Invoke-JobSmoke {
    param($JobArgs)
    $script = Join-Path $script:ScriptDir 'Run-Gmx-Native.ps1'
    $wantedPs = [double](Get-Property $JobArgs 'ps' 100)
    $gpuId = [int](Get-Property $JobArgs 'gpu_id' 0)
    if (-not (Test-Path -LiteralPath $script)) {
        return [ordered]@{ status = 'unsupported'; summary = 'Run-Gmx-Native.ps1 is missing' }
    }
    $out = Join-Path $script:StateDir 'mailbox-smoke.log'
    $line = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $script + '"'
    $line += ' -Ps ' + $wantedPs + ' -GpuId ' + $gpuId + ' -Quiet'
    if ($RepoPath) { $line += ' -RepoPath "' + $RepoPath + '"' }
    if ($Branch) { $line += ' -Branch "' + $Branch + '"' }
    $limit = [math]::Min($MaxJobSeconds, 2400)
    $code = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds $limit
    $report = Read-JsonFile -Path (Join-Path $RepoPath 'results\status\gmx_smoke.json')
    $status = $(if ($code -eq 0) { 'ok' } else { 'fail' })
    $summary = 'smoke exit ' + $code
    $detail = [ordered]@{ exit_code = $code }
    if ($null -ne $report) {
        $version = ''
        $software = Get-Property $report 'software' $null
        if ($null -ne $software) {
            $block = Get-Property $software 'gromacs' $null
            if ($null -ne $block) { $version = [string](Get-Property $block 'version' '') }
        }
        $psDone = Get-Property $report 'ps_completed' 0
        $status = [string](Get-Property $report 'status' $status)
        $summary = ('gmx {0}: {1} ps integrated on {2}' -f $version, $psDone, (Get-Property $report 'accelerator' '?'))
        $detail['report'] = $report
        $detail['artifact'] = 'results/status/gmx_smoke.json'
    }
    return [ordered]@{
        status    = $status
        summary   = $summary
        detail    = $detail
        logs_tail = @(Get-Tail -Path $out -Count 30)
    }
}

$script:GmxAllowList = @(
    '--version', '-version', 'solvate', 'grompp', 'mdrun', 'editconf', 'genion', 'insert-molecules',
    'energy', 'traj', 'check', 'dump', 'select', 'rms', 'distance', 'gyrate', 'make_ndx', 'pdb2gmx',
    'trjconv', 'trjcat', 'convert-tpr', 'genrestr', 'wham', 'do_dssp', 'sasa', 'hbond', 'density',
    'potential', 'bar', 'enemat', 'covar', 'anaeig', 'filter', 'helix', 'sorient', 'order', 'polystat',
    'ram', 'sans', 'sham', 'spatial', 'wheel', 'xpm2ps', 'view', 'nmens', 'cluster'
)

function Invoke-JobGmx {
    param($JobArgs)
    $argv = @(Get-Property $JobArgs 'argv' @())
    if ($argv.Count -eq 0) {
        return [ordered]@{ status = 'unsupported'; summary = 'gmx needs args.argv, e.g. ["--version"]' }
    }
    $first = [string]$argv[0]
    if ($script:GmxAllowList -notcontains $first) {
        return [ordered]@{ status = 'unsupported'; summary = ('gmx subcommand not allowed: ' + $first) }
    }
    foreach ($word in $argv) {
        if ($word -match '[;&|<>`]' -or $word -match '\$\(') {
            return [ordered]@{ status = 'unsupported'; summary = 'shell metacharacters are not allowed in gmx args' }
        }
    }
    $gmx = Get-GmxBinary
    if (-not $gmx) { return [ordered]@{ status = 'fail'; summary = 'gmx.exe not found on this workstation' } }
    $stdinText = ''
    try {
        $stdinText = ConvertTo-StdinText -Value (Get-Property $JobArgs 'stdin_text' $null)
    } catch {
        return [ordered]@{ status = 'unsupported'; summary = $_.Exception.Message }
    }
    $runRoot = Get-CgmdRoot -Name 'run_root' -Default 'F:\cgmd\runs'
    $resultRoot = Get-CgmdRoot -Name 'result_root' -Default 'F:\cgmd\results'
    $requestedWorkdir = [string](Get-Property $JobArgs 'workdir' '')
    if ($requestedWorkdir) {
        $scratch = Resolve-FullPath -Path $requestedWorkdir
        if (-not ((Test-PathUnderRoot -Path $scratch -Root $runRoot) -or
                  (Test-PathUnderRoot -Path $scratch -Root $resultRoot))) {
            return [ordered]@{ status = 'unsupported'; summary = 'gmx workdir must be under run_root or result_root' }
        }
        $out = Join-Path $scratch ('gmx-output-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    } else {
        $scratch = Join-Path $script:StateDir ('gmx-job-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
        $out = Join-Path $scratch 'output.log'
    }
    if (-not (Test-Path -LiteralPath $scratch)) { New-Item -ItemType Directory -Path $scratch -Force | Out-Null }
    $quoted = @()
    foreach ($word in $argv) {
        if ($word -match '\s') { $quoted += ('"' + $word + '"') } else { $quoted += $word }
    }
    $line = '"' + $gmx + '" ' + ($quoted -join ' ')
    $limit = [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' 900))
    $code = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds $limit -WorkingDirectory $scratch -StdinText $stdinText
    $tail = @(Get-Tail -Path $out -Count 40)
    $status = $(if ($code -eq 0) { 'ok' } elseif ($code -eq 124) { 'timeout' } else { 'fail' })
    $headline = ''
    foreach ($candidate in $tail) {
        if ($candidate -match 'Fatal error') { $headline = $candidate.Trim(); break }
    }
    if (-not $headline -and $tail.Count -gt 0) { $headline = [string]$tail[$tail.Count - 1] }
    return [ordered]@{
        status    = $status
        summary   = ('gmx {0} exit {1}: {2}' -f ($argv -join ' '), $code, $headline)
        detail    = [ordered]@{ exit_code = $code; argv = $argv; workdir = $scratch; gmx = $gmx; stdin_supplied = [bool]$stdinText; output_log = $out }
        logs_tail = $tail
    }
}

function Get-ComicPython {
    # A native CPython >= 3.8 as a command prefix ("py -3", "python", ...).  The
    # box still answers "python" with 2.7 in some shells, so the version is
    # checked instead of assumed: that mistake cost a whole round trip before.
    foreach ($prefix in @('py -3', 'python', 'python3')) {
        $exe = ($prefix -split ' ')[0]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $probe = Join-Path $script:StateDir ('python-probe-{0}.txt' -f ([guid]::NewGuid().ToString('N').Substring(0, 6)))
        $code = Invoke-Captured -CommandLine ($prefix + ' -c "import sys;print(sys.version_info[0],sys.version_info[1])"') -OutFile $probe -TimeoutSeconds 30
        if ($code -ne 0) { continue }
        $text = ''
        try { $text = [string](Get-Content -LiteralPath $probe -Raw -ErrorAction SilentlyContinue) } catch { }
        $match = [regex]::Match($text, '(\d+)\s+(\d+)')
        if (-not $match.Success) { continue }
        if ([int]$match.Groups[1].Value -eq 3 -and [int]$match.Groups[2].Value -ge 8) { return $prefix }
    }
    return ''
}

function Invoke-ComicStep {
    # One captured command: exit code, wall clock, log path and (when the script
    # wrote one) its JSON receipt.  Never throws: a crashed step is data.
    param([string]$Name, [string]$CommandLine, [string]$Log, [int]$Limit,
          [string]$ReceiptFile = '', [string]$WorkingDirectory = '')
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $code = Invoke-Captured -CommandLine $CommandLine -OutFile $Log -TimeoutSeconds $Limit -WorkingDirectory $WorkingDirectory
    $watch.Stop()
    $state = 'ok'
    if ($code -eq 124) { $state = 'timeout' }
    elseif ($code -ne 0) { $state = 'fail' }
    $document = $null
    if ($ReceiptFile -and (Test-Path -LiteralPath $ReceiptFile)) {
        $document = Read-JsonFile -Path $ReceiptFile
    }
    return [ordered]@{
        name      = $Name
        status    = $state
        exit_code = $code
        seconds   = [math]::Round($watch.Elapsed.TotalSeconds, 1)
        command   = $CommandLine
        log       = $Log
        receipt   = $document
    }
}

function Invoke-JobComic {
    # Deploy the comic pipelines and provision the local models on this box.
    # This kind is deliberately NOT a shell: the only programs it can start are
    # the two scripts shipped in this repository, with arguments from a
    # whitelist, and every artefact lands under run_root\comic-<stamp> so
    # nothing large can reach the checkout.
    param($JobArgs)
    $action = [string](Get-Property $JobArgs 'action' 'auto')
    $known = @('auto', 'survey', 'deploy', 'models', 'verify')
    if ($known -notcontains $action) {
        return [ordered]@{ status = 'unsupported'
                           summary = ('comic: unknown action "' + $action + '" (auto|survey|deploy|models|verify)') }
    }
    $scripts = Join-Path $RepoPath 'skills\cgmd-hub\scripts'
    $comicScript = Join-Path $scripts 'deploy_comic.py'
    $modelScript = Join-Path $scripts 'deploy_models.py'
    foreach ($file in @($comicScript, $modelScript)) {
        if (-not (Test-Path -LiteralPath $file)) {
            return [ordered]@{ status = 'unsupported'; summary = ('comic: missing ' + $file) }
        }
    }
    $python = Get-ComicPython
    if (-not $python) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'comic: no native Python >= 3.8 (tried py -3, python, python3)' }
    }
    $only = [string](Get-Property $JobArgs 'only' 'core')
    if ($only -notmatch '^[A-Za-z0-9_,+-]+$') {
        return [ordered]@{ status = 'unsupported'; summary = 'comic: invalid "only" value' }
    }
    $appsRoot = [string](Get-Property $JobArgs 'apps_root' 'F:\apps')
    $modelRoot = [string](Get-Property $JobArgs 'model_root' '')
    $runRoot = Get-CgmdRoot -Name 'run_root' -Default 'F:\cgmd\runs'
    if (-not $modelRoot) { $modelRoot = Join-Path (Split-Path -Parent $runRoot) 'models' }
    foreach ($dirPath in @($appsRoot, $modelRoot)) {
        if ($dirPath -notmatch '^[A-Za-z]:\\[A-Za-z0-9_ .:\\-]*$') {
            return [ordered]@{ status = 'unsupported'; summary = ('comic: invalid path ' + $dirPath) }
        }
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $workdir = Join-Path $runRoot ('comic-' + $stamp)
    foreach ($dir in @($workdir, $modelRoot)) {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
    $budget = [int](Get-Property $JobArgs 'timeout_s' $MaxJobSeconds)
    $budget = [math]::Max(300, [math]::Min($MaxJobSeconds, $budget))
    $skipToonflow = [bool](Get-Property $JobArgs 'skip_toonflow' $true)
    $surveyFile = Join-Path $workdir 'models-survey.json'
    $installFile = Join-Path $workdir 'models-install.json'
    $verifyFile = Join-Path $workdir 'models-verify.json'
    $comicReceipt = Join-Path $appsRoot '_receipt.json'
    $steps = New-Object System.Collections.ArrayList
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $quote = '"'

    if ($action -eq 'auto' -or $action -eq 'survey') {
        $limit = [int][math]::Max(60, [math]::Min(900, $budget - $watch.Elapsed.TotalSeconds))
        $line = $python + ' ' + $quote + $modelScript + $quote + ' --action survey --out ' + $quote + $surveyFile + $quote + ' --quiet'
        [void]$steps.Add((Invoke-ComicStep -Name 'models-survey' -CommandLine $line -Log (Join-Path $workdir 'models-survey.log') -Limit $limit -ReceiptFile $surveyFile -WorkingDirectory $workdir))
    }
    if ($action -eq 'auto' -or $action -eq 'deploy') {
        $limit = [int][math]::Max(60, [math]::Min(2400, $budget - $watch.Elapsed.TotalSeconds))
        $line = $python + ' ' + $quote + $comicScript + $quote + ' --root ' + $quote + $appsRoot + $quote
        if ($skipToonflow) { $line += ' --skip-toonflow' }
        [void]$steps.Add((Invoke-ComicStep -Name 'comic-deploy' -CommandLine $line -Log (Join-Path $workdir 'comic-deploy.log') -Limit $limit -ReceiptFile $comicReceipt -WorkingDirectory $workdir))
    }
    if ($action -eq 'auto' -or $action -eq 'models') {
        $limit = [int][math]::Max(60, [math]::Min(3600, $budget - $watch.Elapsed.TotalSeconds))
        $soft = [int][math]::Max(60, $budget - $watch.Elapsed.TotalSeconds - 90)
        $line = $python + ' ' + $quote + $modelScript + $quote + ' --action install --only ' + $only + ' --root ' + $quote + $modelRoot + $quote + ' --deadline-seconds ' + $soft + ' --out ' + $quote + $installFile + $quote + ' --quiet'
        [void]$steps.Add((Invoke-ComicStep -Name 'models-install' -CommandLine $line -Log (Join-Path $workdir 'models-install.log') -Limit $limit -ReceiptFile $installFile -WorkingDirectory $workdir))
    }
    if ($action -eq 'auto' -or $action -eq 'verify' -or $action -eq 'models') {
        $limit = [int][math]::Max(60, [math]::Min(600, $budget - $watch.Elapsed.TotalSeconds))
        $line = $python + ' ' + $quote + $modelScript + $quote + ' --action verify --only ' + $only + ' --root ' + $quote + $modelRoot + $quote + ' --out ' + $quote + $verifyFile + $quote + ' --quiet'
        [void]$steps.Add((Invoke-ComicStep -Name 'models-verify' -CommandLine $line -Log (Join-Path $workdir 'models-verify.log') -Limit $limit -ReceiptFile $verifyFile -WorkingDirectory $workdir))
    }
    $watch.Stop()

    $states = @()
    $bits = @()
    foreach ($step in $steps) {
        $states += [string]$step['status']
        $text = ''
        if ($step['receipt'] -and $step['receipt']['summary']) { $text = [string]$step['receipt']['summary'] }
        else { $text = ($step['name'] + ' exit ' + [string]$step['exit_code']) }
        $bits += $text
    }
    $status = 'ok'
    if ($states -contains 'fail') { $status = 'fail' }
    elseif ($states -contains 'timeout') { $status = 'timeout' }
    $summary = 'comic ' + $action + ' -> ' + $status + ': ' + ($bits -join '; ')
    $lastLog = ''
    foreach ($step in $steps) { if ($step['log']) { $lastLog = [string]$step['log'] } }
    return [ordered]@{
        status    = $status
        summary   = $summary
        detail    = [ordered]@{
            action        = $action
            status        = $status
            python        = $python
            workdir       = $workdir
            model_root    = $modelRoot
            apps_root     = $appsRoot
            only          = $only
            skip_toonflow = $skipToonflow
            seconds       = [math]::Round($watch.Elapsed.TotalSeconds, 1)
            budget_s      = $budget
            steps         = @($steps)
        }
        logs_tail = @(Get-Tail -Path $lastLog -Count 40)
    }
}

function Invoke-JobVideo {
    # Install the text-to-video stack and render one clip from the weights this
    # box already holds (SD 1.5 + AnimateDiff v2 + the ft-MSE VAE).  Same
    # contract as Invoke-JobComic: NOT a shell - the only program it may start is
    # deploy_video.py from this repository, every argument comes from a
    # whitelist, and wheels and clips stay under run_root so nothing large can
    # reach the checkout.
    param($JobArgs)
    $action = [string](Get-Property $JobArgs 'action' 'auto')
    $known = @('auto', 'survey', 'install', 'render', 'animate')
    if ($known -notcontains $action) {
        return [ordered]@{ status = 'unsupported'
                           summary = ('video: unknown action "' + $action + '" (auto|survey|install|render|animate)') }
    }
    $videoScript = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'deploy_video.py'
    if (-not (Test-Path -LiteralPath $videoScript)) {
        return [ordered]@{ status = 'unsupported'; summary = ('video: missing ' + $videoScript) }
    }
    $python = Get-ComicPython
    if (-not $python) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'video: no native Python >= 3.8 (tried py -3, python, python3)' }
    }
    $runRoot = Get-CgmdRoot -Name 'run_root' -Default 'F:\cgmd\runs'
    $modelRoot = [string](Get-Property $JobArgs 'model_root' '')
    if (-not $modelRoot) { $modelRoot = Join-Path (Split-Path -Parent $runRoot) 'models' }
    $workRoot = Join-Path (Split-Path -Parent $runRoot) 'video'
    foreach ($dirPath in @($modelRoot, $workRoot)) {
        if ($dirPath -notmatch '^[A-Za-z]:\\[A-Za-z0-9_ .:\\-]*$') {
            return [ordered]@{ status = 'unsupported'; summary = ('video: invalid path ' + $dirPath) }
        }
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $rundir = Join-Path $runRoot ('video-' + $stamp)
    foreach ($dir in @($rundir, $workRoot, $modelRoot)) {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
    $prompt = [string](Get-Property $JobArgs 'prompt' 'a paper boat drifting down a rainy street, cinematic')
    $prompt = ($prompt -replace '[\r\n"]', ' ').Trim()
    if ($prompt.Length -gt 300) { $prompt = $prompt.Substring(0, 300) }
    $stepsDefault = 12
    if ($action -eq 'animate') { $stepsDefault = 20 }
    $embedDefault = 1200000
    if ($action -eq 'animate') { $embedDefault = 3500000 }
    $frames = [int](Get-Property $JobArgs 'frames' 16)
    $steps = [int](Get-Property $JobArgs 'steps' $stepsDefault)
    $size = [int](Get-Property $JobArgs 'size' 512)
    $fps = [int](Get-Property $JobArgs 'fps' 8)
    $seed = [int](Get-Property $JobArgs 'seed' 42)
    $embed = [int](Get-Property $JobArgs 'embed_max_bytes' $embedDefault)
    $strength = [double](Get-Property $JobArgs 'strength' 0.65)
    $format = [string](Get-Property $JobArgs 'format' 'both')
    $wanted = ''
    $frames = [math]::Max(8, [math]::Min(24, $frames))
    $steps = [math]::Max(4, [math]::Min(30, $steps))
    $size = [math]::Max(256, [math]::Min(640, $size))
    $fps = [math]::Max(6, [math]::Min(24, $fps))
    $embed = [math]::Max(0, [math]::Min(4000000, $embed))
    $strength = [math]::Max(0.2, [math]::Min(0.9, $strength))
    $budget = [int](Get-Property $JobArgs 'timeout_s' $MaxJobSeconds)
    $budget = [math]::Max(300, [math]::Min($MaxJobSeconds, $budget))
    $receiptFile = Join-Path $rundir 'video-receipt.json'
    $logFile = Join-Path $rundir 'video.log'
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $quote = '"'
    # stop well before the runner's own ceiling so the receipt is written
    $soft = [int][math]::Max(60, $budget - $watch.Elapsed.TotalSeconds - 90)
    $limit = [int][math]::Max(120, $budget - $watch.Elapsed.TotalSeconds - 30)
    $line = $python + ' ' + $quote + $videoScript + $quote + ' --action ' + $action
    $line += ' --root ' + $quote + $modelRoot + $quote + ' --work ' + $quote + $workRoot + $quote
    $line += ' --deadline-seconds ' + [string]$soft + ' --frames ' + [string]$frames
    $line += ' --steps ' + [string]$steps + ' --size ' + [string]$size + ' --fps ' + [string]$fps
    $line += ' --seed ' + [string]$seed + ' --embed-max-bytes ' + [string]$embed
    # animate is the only action that reads a still, and until this line existed
    # the worker accepted the action and then rendered from the prompt alone -
    # a sticker job that quietly ignored the sticker.  Two shapes are allowed:
    # an absolute path on that box, or a repo-relative stickers/... path that the
    # script resolves under the checkout it already has.
    if ($action -eq 'animate') {
        $wanted = [string](Get-Property $JobArgs 'image' '')
        if (-not $wanted) {
            return [ordered]@{ status = 'unsupported'
                               summary = 'video: animate needs args.image (a still to animate)' }
        }
        $absolute = $wanted -match '^[A-Za-z]:\\[A-Za-z0-9_ .\\-]*\.(png|jpg|jpeg)$'
        $relative = $wanted -match '^stickers/[A-Za-z0-9_./-]*\.(png|jpg|jpeg)$'
        if (-not ($absolute -or $relative) -or $wanted.Contains('..')) {
            return [ordered]@{ status = 'unsupported'; summary = ('video: invalid image path ' + $wanted) }
        }
        if ($format -notin @('both', 'gif', 'mp4')) {
            return [ordered]@{ status = 'unsupported'; summary = ('video: format must be both|gif|mp4, not ' + $format) }
        }
        $line += ' --image ' + $quote + $wanted + $quote
        $line += ' --strength ' + [string]$strength + ' --format ' + $format
    }
    $line += ' --prompt ' + $quote + $prompt + $quote
    $line += ' --out ' + $quote + $receiptFile + $quote + ' --quiet'
    $step = Invoke-ComicStep -Name ('video-' + $action) -CommandLine $line -Log $logFile -Limit $limit -ReceiptFile $receiptFile -WorkingDirectory $rundir
    $watch.Stop()
    $status = [string]$step['status']
    $receipt = $step['receipt']
    $text = 'video ' + $action + ' exit ' + [string]$step['exit_code']
    $carried = [string](Get-Property $receipt 'summary' '')
    if ($carried) { $text = $carried }
    # a receipt that says "deferred" is progress, not a failure: the next run of
    # the schedule picks the wheel up where this one stopped
    $waiting = @(Get-Property $receipt 'deferred' @())
    if ($waiting.Count -gt 0) { $status = 'ok' }
    return [ordered]@{
        status    = $status
        summary   = ('video ' + $action + ' -> ' + $status + ': ' + $text)
        detail    = [ordered]@{
            action    = $action
            status    = $status
            python    = $python
            rundir    = $rundir
            work      = $workRoot
            model_root = $modelRoot
            prompt    = $prompt
            frames    = $frames
            steps     = $steps
            size      = $size
            fps       = $fps
            seed      = $seed
            seconds   = [math]::Round($watch.Elapsed.TotalSeconds, 1)
            budget_s  = $budget
            command   = $line
            receipt   = $receipt
        }
        logs_tail = @(Get-Tail -Path $logFile -Count 40)
    }
}

function Invoke-JobToonflow {
    # Install and start Toonflow (the 23k-star AI short-drama studio) on this box.
    # Same contract as Invoke-JobVideo: NOT a shell - the only program it may
    # start is deploy_toonflow.py from this repository, every argument comes
    # from a whitelist, and the repo, tools, logs and data all stay under
    # apps_root so nothing large can reach the checkout.
    param($JobArgs)
    $action = [string](Get-Property $JobArgs 'action' 'auto')
    $known = @('auto', 'survey', 'install', 'start')
    if ($known -notcontains $action) {
        return [ordered]@{ status = 'unsupported'
                           summary = ('toonflow: unknown action "' + $action + '" (auto|survey|install|start)') }
    }
    $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'deploy_toonflow.py'
    if (-not (Test-Path -LiteralPath $scriptFile)) {
        return [ordered]@{ status = 'unsupported'; summary = ('toonflow: missing ' + $scriptFile) }
    }
    $python = Get-ComicPython
    if (-not $python) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'toonflow: no native Python >= 3.8 (tried py -3, python, python3)' }
    }
    $runRoot = Get-CgmdRoot -Name 'run_root' -Default 'F:\cgmd\runs'
    $appsRoot = [string](Get-Property $JobArgs 'apps_root' '')
    if (-not $appsRoot) { $appsRoot = 'F:\apps\Toonflow' }
    $workRoot = Join-Path (Split-Path -Parent $runRoot) 'toonflow'
    foreach ($dirPath in @($appsRoot, $workRoot)) {
        if ($dirPath -notmatch '^[A-Za-z]:\\[A-Za-z0-9_ .:\\-]*$') {
            return [ordered]@{ status = 'unsupported'; summary = ('toonflow: invalid path ' + $dirPath) }
        }
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $rundir = Join-Path $runRoot ('toonflow-' + $stamp)
    foreach ($dir in @($rundir, $workRoot, $appsRoot)) {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
    $budget = [int](Get-Property $JobArgs 'timeout_s' $MaxJobSeconds)
    $budget = [math]::Max(300, [math]::Min($MaxJobSeconds, $budget))
    $receiptFile = Join-Path $rundir 'toonflow-receipt.json'
    $logFile = Join-Path $rundir 'toonflow.log'
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $quote = '"'
    # stop well before the runner's own ceiling so the receipt is written
    $soft = [int][math]::Max(60, $budget - $watch.Elapsed.TotalSeconds - 90)
    $limit = [int][math]::Max(120, $budget - $watch.Elapsed.TotalSeconds - 30)
    $line = $python + ' ' + $quote + $scriptFile + $quote + ' --action ' + $action
    $line += ' --apps ' + $quote + $appsRoot + $quote + ' --work ' + $quote + $workRoot + $quote
    $line += ' --deadline-seconds ' + [string]$soft
    $line += ' --out ' + $quote + $receiptFile + $quote + ' --quiet'
    $step = Invoke-ComicStep -Name ('toonflow-' + $action) -CommandLine $line -Log $logFile -Limit $limit -ReceiptFile $receiptFile -WorkingDirectory $rundir
    $watch.Stop()
    $status = [string]$step['status']
    $receipt = $step['receipt']
    $text = 'toonflow ' + $action + ' exit ' + [string]$step['exit_code']
    $carried = [string](Get-Property $receipt 'summary' '')
    if ($carried) { $text = $carried }
    # a receipt that says "deferred" is progress: the next dispatch continues
    $waiting = @(Get-Property $receipt 'deferred' @())
    if ($waiting.Count -gt 0) { $status = 'ok' }
    return [ordered]@{
        status    = $status
        summary   = ('toonflow ' + $action + ' -> ' + $status + ': ' + $text)
        detail    = [ordered]@{
            action    = $action
            status    = $status
            python    = $python
            rundir    = $rundir
            apps_root = $appsRoot
            work      = $workRoot
            seconds   = [math]::Round($watch.Elapsed.TotalSeconds, 1)
            budget_s  = $budget
            command   = $line
            receipt   = $receipt
        }
        logs_tail = @(Get-Tail -Path $logFile -Count 40)
    }
}

function Invoke-JobComfy {
    # A local ComfyUI is the generator Toonflow draws from, so this kind exists
    # to stand one up without a cloud account.  Same contract as the others:
    # NOT a shell - the only program it may start is deploy_comfy.py from this
    # repository, every number and string is clamped first, and the weights stay
    # where they already are (models_root) instead of being copied into apps.
    param($JobArgs)
    $action = [string](Get-Property $JobArgs 'action' 'auto')
    $known = @('auto', 'survey', 'install', 'start', 'restart', 'image', 'wallpaper', 'embed', 'drive_stage', 'video4k', 'wan_video', 'scene', 'ipadapter')
    if ($known -notcontains $action) {
        return [ordered]@{ status = 'unsupported'
                           summary = ('comfy: unknown action "' + $action + '" (auto|survey|install|start|restart|image|wallpaper|embed|drive_stage|video4k|wan_video|scene|ipadapter|browser)') }
    }
    $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'deploy_comfy.py'
    if (-not (Test-Path -LiteralPath $scriptFile)) {
        return [ordered]@{ status = 'unsupported'; summary = ('comfy: missing ' + $scriptFile) }
    }
    $python = Get-ComicPython
    if (-not $python) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'comfy: no native Python >= 3.8 (tried py -3, python, python3)' }
    }
    $runRoot = Get-CgmdRoot -Name 'run_root' -Default 'F:\cgmd\runs'
    $modelRoot = [string](Get-Property $JobArgs 'model_root' '')
    if (-not $modelRoot) { $modelRoot = Join-Path (Split-Path -Parent $runRoot) 'models\ComfyUI\models' }
    $appsRoot = [string](Get-Property $JobArgs 'apps_root' '')
    if (-not $appsRoot) { $appsRoot = 'F:\apps\ComfyUI' }
    $workRoot = Join-Path (Split-Path -Parent $runRoot) 'comfy'
    foreach ($dirPath in @($appsRoot, $workRoot, $modelRoot)) {
        if ($dirPath -notmatch '^[A-Za-z]:\\[A-Za-z0-9_ .:\\-]*$') {
            return [ordered]@{ status = 'unsupported'; summary = ('comfy: invalid path ' + $dirPath) }
        }
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $rundir = Join-Path $runRoot ('comfy-' + $stamp)
    foreach ($dir in @($rundir, $workRoot, $appsRoot)) {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
    $prompt = [string](Get-Property $JobArgs 'prompt' 'anime style, a high school girl by the window, cel shading, soft light')
    $negative = [string](Get-Property $JobArgs 'negative' '')
    $promptPath = [string](Get-Property $JobArgs 'prompt_path' '')
    if ($action -eq 'wan_video' -and $promptPath) {
        if ($promptPath -notmatch '^results/cgmd/krea2/specs/[A-Za-z0-9_.-]+\.json$') {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: invalid Wan prompt path' }
        }
        $fullPromptPath = Join-Path $RepoPath ($promptPath -replace '/', '\')
        if (-not (Test-Path -LiteralPath $fullPromptPath -PathType Leaf)) {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: Wan prompt file missing' }
        }
        $promptDoc = Read-JsonFile -Path $fullPromptPath
        if ($null -eq $promptDoc) { return [ordered]@{ status = 'unsupported'; summary = 'comfy: Wan prompt file invalid' } }
        $prompt = [string](Get-Property $promptDoc 'prompt' $prompt)
        $negative = [string](Get-Property $promptDoc 'negative' $negative)
    }
    $prompt = ($prompt -replace '[\r\n"]', ' ').Trim()
    if ($prompt.Length -gt 400) { $prompt = $prompt.Substring(0, 400) }
    $negative = ($negative -replace '[\r\n"]', ' ').Trim()
    if ($negative.Length -gt 300) { $negative = $negative.Substring(0, 300) }
    $size = [int](Get-Property $JobArgs 'size' 512)
    $steps = [int](Get-Property $JobArgs 'steps' 12)
    $seed = [int](Get-Property $JobArgs 'seed' 42)
    $size = [math]::Max(384, [math]::Min(768, $size))
    $steps = [math]::Max(4, [math]::Min(30, $steps))
    $seed = [math]::Max(0, [math]::Min(2147483647, $seed))
    $budget = [int](Get-Property $JobArgs 'timeout_s' $MaxJobSeconds)
    $budget = [math]::Max(300, [math]::Min($MaxJobSeconds, $budget))
    $receiptFile = Join-Path $rundir 'comfy-receipt.json'
    $logFile = Join-Path $rundir 'comfy.log'
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $quote = '"'
    $soft = [int][math]::Max(60, $budget - $watch.Elapsed.TotalSeconds - 90)
    $limit = [int][math]::Max(120, $budget - $watch.Elapsed.TotalSeconds - 30)
    $line = $python + ' ' + $quote + $scriptFile + $quote + ' --action ' + $action
    $line += ' --apps ' + $quote + $appsRoot + $quote + ' --work ' + $quote + $workRoot + $quote
    $line += ' --models ' + $quote + $modelRoot + $quote
    $line += ' --deadline-seconds ' + [string]$soft
    $line += ' --size ' + [string]$size + ' --steps ' + [string]$steps + ' --seed ' + [string]$seed
    $line += ' --prompt ' + $quote + $prompt + $quote
    $line += ' --outdir ' + $quote + (Join-Path $rundir 'preview') + $quote
    if ($negative) { $line += ' --negative ' + $quote + $negative + $quote }
    if ($action -eq 'scene') {
        $count = [int](Get-Property $JobArgs 'count' 3)
        $count = [math]::Max(1, [math]::Min(8, $count))
        $line += ' --count ' + [string]$count
    }
    if ($action -eq 'wan_video') {
        $wanted = [string](Get-Property $JobArgs 'image' '')
        if ($wanted -and $wanted -notmatch '^latest:[A-Za-z0-9_,]+$' -and
            ($wanted -notmatch '^[A-Za-z]:\\[^\r\n\"?*<>|]*\.(png|jpg|jpeg|webp)$' -or
             $wanted -match '(^|\\)\.\.($|\\)')) {
            return [ordered]@{ status = 'unsupported'; summary = ('comfy: invalid Wan image path ' + $wanted) }
        }
        $width = [int](Get-Property $JobArgs 'width' 1024)
        $height = [int](Get-Property $JobArgs 'height' 576)
        $frames = [int](Get-Property $JobArgs 'frames' 49)
        $fps = [int](Get-Property $JobArgs 'fps' 24)
        $cfg = [double](Get-Property $JobArgs 'cfg' 5.0)
        $shift = [double](Get-Property $JobArgs 'shift' 8.0)
        $width = [math]::Max(256, [math]::Min(1280, $width))
        $height = [math]::Max(256, [math]::Min(720, $height))
        $frames = [math]::Max(5, [math]::Min(121, $frames))
        $fps = [math]::Max(1, [math]::Min(60, $fps))
        $cfg = [math]::Max(0.0, [math]::Min(15.0, $cfg))
        $shift = [math]::Max(0.1, [math]::Min(15.0, $shift))
        if ($width % 32 -ne 0 -or $height % 32 -ne 0 -or ($frames - 1) % 4 -ne 0) {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: Wan width/height must be multiples of 32 and frames must be 1 mod 4' }
        }
        $line += ' --width ' + [string]$width + ' --height ' + [string]$height
        $line += ' --frames ' + [string]$frames + ' --fps ' + [string]$fps
        $line += ' --cfg ' + $cfg.ToString('0.###', [System.Globalization.CultureInfo]::InvariantCulture)
        $line += ' --shift ' + $shift.ToString('0.###', [System.Globalization.CultureInfo]::InvariantCulture)
        if ($wanted) { $line += ' --image ' + $quote + $wanted + $quote }
        if ([bool](Get-Property $JobArgs 'survey_only' $false)) { $line += ' --survey-only' }
        if ([bool](Get-Property $JobArgs 'install_only' $false)) { $line += ' --install-only' }
        if ([bool](Get-Property $JobArgs 'delivery4k' $false)) { $line += ' --delivery4k' }
    }
    if ($action -eq 'video4k') {
        # an absolute path only: the clip has to already live on this machine,
        # and nothing here resolves a path on the caller's behalf
        $wanted = [string](Get-Property $JobArgs 'file' '')
        if ($wanted -notmatch '^[A-Za-z]:\\[^\r\n\"?*<>|]*\.mp4$' -or
            $wanted -match '(^|\\)\.\.($|\\)') {
            return [ordered]@{ status = 'unsupported'; summary = ('comfy: invalid video path ' + $wanted) }
        }
        $crop = [string](Get-Property $JobArgs 'crop' '')
        if ($crop -and ($crop -notmatch '^[0-9]{1,5}:[0-9]{1,5}:[0-9]{1,5}:[0-9]{1,5}$')) {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: crop must be W:H:X:Y' }
        }
        $rate = [int](Get-Property $JobArgs 'fps' 24)
        $rate = [math]::Max(1, [math]::Min(60, $rate))
        $line += ' --file ' + $quote + $wanted + $quote + ' --fps ' + [string]$rate
        if ($crop) { $line += ' --crop ' + $quote + $crop + $quote }
    }
    if ($action -eq 'drive_stage') {
        $wanted = [string](Get-Property $JobArgs 'file' '')
        if ($wanted -notmatch '^latest:west_(wan4k|wan_native|krea08)$' -and
            ($wanted -notmatch '^F:\\cgmd\\runs\\[^\r\n\"?*<>|]*\.(png|jpg|jpeg|webp|mp4)$' -or
             $wanted -match '(^|\\)\.\.($|\\)')) {
            return [ordered]@{ status = 'unsupported'; summary = ('comfy: invalid Drive staging source ' + $wanted) }
        }
        $name = [string](Get-Property $JobArgs 'filename' '')
        if ($name -and $name -notmatch '^[A-Za-z0-9_.-]{1,100}$') {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: invalid Drive delivery filename' }
        }
        $hash = [string](Get-Property $JobArgs 'sha256' '')
        if ($hash -and $hash -notmatch '^[A-Fa-f0-9]{64}$') {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: invalid Drive staging SHA-256' }
        }
        $bytes = [long](Get-Property $JobArgs 'bytes' 0)
        if ($bytes -lt 0 -or $bytes -gt 200000000) {
            return [ordered]@{ status = 'unsupported'; summary = 'comfy: invalid Drive staging size' }
        }
        $line += ' --file ' + $quote + $wanted + $quote
        if ($name) { $line += ' --drive-filename ' + $quote + $name + $quote }
        if ($hash) { $line += ' --expected-sha256 ' + $hash }
        if ($bytes) { $line += ' --expected-bytes ' + [string]$bytes }
    }
    if ($action -eq 'embed') {
        $wanted = [string](Get-Property $JobArgs 'file' '')
        if ($wanted -notmatch '^[A-Za-z]:\\[^\r\n\"?*<>|]*\.(png|jpg|jpeg|mp4)$' -or
            $wanted -match '(^|\\)\.\.($|\\)') {
            return [ordered]@{ status = 'unsupported'; summary = ('comfy: invalid image path ' + $wanted) }
        }
        $asJpeg = [bool](Get-Property $JobArgs 'to_jpeg' $false)
        $offset = [int](Get-Property $JobArgs 'offset' 0)
        $offset = [math]::Max(0, [math]::Min(40000000, $offset))
        $chunk = [int](Get-Property $JobArgs 'chunk_bytes' 4000000)
        $chunk = [math]::Max(200000, [math]::Min(8000000, $chunk))
        # q3 keeps a 4K frame under one push, but it stair-steps the flat gradients
        # this artwork is made of.  The caller decides now, 1..31 as mjpeg uses it.
        $quality = [int](Get-Property $JobArgs 'jpeg_quality' 3)
        $quality = [math]::Max(1, [math]::Min(31, $quality))
        $line += ' --file ' + $quote + $wanted + $quote + ' --offset ' + [string]$offset
        $line += ' --chunk-bytes ' + [string]$chunk
        $line += ' --runs ' + $quote + $runRoot + $quote
        if ($asJpeg) { $line += ' --to-jpeg --jpeg-quality ' + [string]$quality }
    }
    $line += ' --out ' + $quote + $receiptFile + $quote + ' --quiet'
    $step = Invoke-ComicStep -Name ('comfy-' + $action) -CommandLine $line -Log $logFile -Limit $limit -ReceiptFile $receiptFile -WorkingDirectory $rundir
    $watch.Stop()
    $status = [string]$step['status']
    $receipt = $step['receipt']
    $text = 'comfy ' + $action + ' exit ' + [string]$step['exit_code']
    $carried = [string](Get-Property $receipt 'summary' '')
    if ($carried) { $text = $carried }
    $waiting = @(Get-Property $receipt 'deferred' @())
    if ($waiting.Count -gt 0) { $status = 'ok' }
    return [ordered]@{
        status    = $status
        summary   = ('comfy ' + $action + ' -> ' + $status + ': ' + $text)
        detail    = [ordered]@{
            action    = $action
            status    = $status
            python    = $python
            rundir    = $rundir
            apps_root = $appsRoot
            model_root = $modelRoot
            work      = $workRoot
            prompt    = $prompt
            size      = $size
            steps     = $steps
            seed      = $seed
            seconds   = [math]::Round($watch.Elapsed.TotalSeconds, 1)
            budget_s  = $budget
            command   = $line
            receipt   = $receipt
        }
        logs_tail = @(Get-Tail -Path $logFile -Count 40)
    }
}

function Invoke-JobDouyin {
    # Fetching the original photos of a Douyin image post is the first step of
    # a douyin replication delivery: nothing downstream is honest unless the
    # bytes on disk are the untouched uploads.  This is deliberately NOT a
    # shell - the only program it may start is fetch_douyin.py from this
    # repository, the link must be a plain http(s) URL, and the files land
    # under results\cgmd\douyin\<stamp> so the normal publish step carries them
    # back to the branch the caller reads.
    param($JobArgs)
    $packageDir = [string](Get-Property $JobArgs 'package_dir' '')
    if ($packageDir) {
        # Explicit, bounded opt-in for a fetch that already completed.  Normal
        # downloads stay ignored in git; packaging a known timestamp directory
        # is how a requested reference is transferred back to the workspace.
        if ($packageDir -notmatch '^\d{8}-\d{6}$') {
            return [ordered]@{ status = 'unsupported'; summary = 'douyin: package_dir must be a yyyymmdd-HHMMSS directory name' }
        }
        $douyinRoot = [System.IO.Path]::GetFullPath((Join-Path (Join-Path $RepoPath 'results') 'cgmd\douyin'))
        $packageRoot = [System.IO.Path]::GetFullPath((Join-Path $douyinRoot $packageDir))
        if (-not $packageRoot.StartsWith($douyinRoot + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
            return [ordered]@{ status = 'unsupported'; summary = 'douyin: package_dir escapes the results directory' }
        }
        $receiptPath = Join-Path $packageRoot 'receipt.json'
        if (-not (Test-Path -LiteralPath $receiptPath -PathType Leaf)) {
            return [ordered]@{ status = 'unsupported'; summary = 'douyin: package_dir has no receipt.json' }
        }
        $allowed = @('.jpg', '.jpeg', '.png', '.webp', '.mp4', '.mov', '.m4v', '.webm', '.json', '.md')
        $files = @(Get-ChildItem -LiteralPath $packageRoot -File | Where-Object { $allowed -contains $_.Extension.ToLowerInvariant() })
        $totalBytes = [long](($files | Measure-Object -Property Length -Sum).Sum)
        if ($files.Count -eq 0 -or $files.Count -gt 32 -or $totalBytes -gt 64MB) {
            return [ordered]@{ status = 'unsupported'; summary = ('douyin: package_dir exceeds bounds ({0} files, {1} bytes)' -f $files.Count, $totalBytes) }
        }
        $relRoot = ('results/cgmd/douyin/' + $packageDir)
        $relFiles = @($files | ForEach-Object { ($relRoot + '/' + $_.Name) })
        $add = Invoke-Git -Directory $RepoPath -GitArgs (@('add', '-f', '--') + $relFiles)
        if ($add.Code -ne 0) {
            return [ordered]@{ status = 'fail'; summary = ('douyin: package git add failed: ' + ([string]$add.Output).Trim()) }
        }
        return [ordered]@{
            status  = 'ok'
            summary = ('douyin -> ok: packaged {0} file(s), {1} bytes from {2}' -f $files.Count, $totalBytes, $packageDir)
            detail  = [ordered]@{ package_dir = $packageDir; files = $relFiles; bytes = $totalBytes }
        }
    }
    $url = [string](Get-Property $JobArgs 'url' '')
    if (-not $url) {
        return [ordered]@{ status = 'unsupported'; summary = 'douyin needs args.url (a v.douyin.com or iesdouyin link) or args.package_dir' }
    }
    if ($url -notmatch '^https?://[A-Za-z0-9._~:/?#\[\]@!$&''()*+,;=%-]+$') {
        return [ordered]@{ status = 'unsupported'; summary = 'douyin: url must be a plain http(s) link' }
    }
    $engine = ([string](Get-Property $JobArgs 'engine' 'auto')).ToLowerInvariant()
    if (@('auto', 'http', 'playwright') -notcontains $engine) {
        return [ordered]@{ status = 'unsupported'; summary = ('douyin: engine must be auto|http|playwright, got ' + $engine) }
    }
    $max = [int](Get-Property $JobArgs 'max' 0)
    $max = [math]::Max(0, [math]::Min(60, $max))

    $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'fetch_douyin.py'
    if (-not (Test-Path -LiteralPath $scriptFile)) {
        return [ordered]@{ status = 'unsupported'; summary = ('douyin: missing ' + $scriptFile) }
    }
    $python = Get-ComicPython
    if (-not $python) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'douyin: no native Python >= 3.8 (tried py -3, python, python3)' }
    }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $outRoot = Join-Path (Join-Path (Join-Path $RepoPath 'results') 'cgmd\douyin') $stamp
    if (-not (Test-Path -LiteralPath $outRoot)) { New-Item -ItemType Directory -Path $outRoot -Force | Out-Null }
    $receiptFile = Join-Path $outRoot 'receipt.json'
    $logFile = Join-Path $script:StateDir ('douyin-' + $stamp + '.log')

    $quote = '"'
    $line = $python + ' ' + $quote + $scriptFile + $quote
    $line += ' --url ' + $quote + $url + $quote
    $line += ' --outdir ' + $quote + $outRoot + $quote
    $line += ' --out ' + $quote + $receiptFile + $quote
    $line += ' --engine ' + $engine + ' --max ' + [string]$max + ' --quiet'
    $limit = [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' 900))
    $limit = [math]::Max(120, $limit)

    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $code = Invoke-Captured -CommandLine $line -OutFile $logFile -TimeoutSeconds $limit -WorkingDirectory $outRoot
    $watch.Stop()
    $receipt = Read-JsonFile -Path $receiptFile
    $status = $(if ($code -eq 124) { 'timeout' } elseif ($code -eq 0) { 'ok' } else { 'fail' })
    if ($null -ne $receipt -and -not [bool](Get-Property $receipt 'ok' $false)) { $status = 'fail' }
    $summary = $(if ($null -ne $receipt) { [string](Get-Property $receipt 'summary' '') } else { '' })
    if (-not $summary) { $summary = ('douyin fetch exit ' + $code) }
    return [ordered]@{
        status    = $status
        summary   = ('douyin -> ' + $status + ': ' + $summary)
        detail    = [ordered]@{
            url       = $url
            engine    = $engine
            python    = $python
            outdir    = $outRoot
            seconds   = [math]::Round($watch.Elapsed.TotalSeconds, 1)
            exit_code = $code
            command   = $line
            receipt   = $receipt
        }
        logs_tail = @(Get-Tail -Path $logFile -Count 40)
    }
}

function Invoke-JobBrowser {
    # A driveable browser is what a Douyin share page needs (it renders the post
    # only after load, so the photo URLs exist in the network responses and
    # nowhere else) and what the panel's computer-use work needs.  Installing it
    # is the one thing an agent cannot do from outside, so it is a job.
    # Bounded like every other kind: the only program it may start is
    # install_browser.py from this repository, and it only ever installs
    # playwright + its chromium build.
    param($JobArgs)
    $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'install_browser.py'
    if (-not (Test-Path -LiteralPath $scriptFile)) {
        return [ordered]@{ status = 'unsupported'; summary = ('browser: missing ' + $scriptFile) }
    }
    $python = Get-ComicPython
    if (-not $python) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'browser: no native Python >= 3.8 (tried py -3, python, python3)' }
    }
    $checkOnly = [bool](Get-Property $JobArgs 'check_only' $false)

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $outRoot = Join-Path (Join-Path (Join-Path $RepoPath 'results') 'cgmd\browser') $stamp
    if (-not (Test-Path -LiteralPath $outRoot)) { New-Item -ItemType Directory -Path $outRoot -Force | Out-Null }
    $receiptFile = Join-Path $outRoot 'receipt.json'
    $logFile = Join-Path $script:StateDir ('browser-' + $stamp + '.log')

    $quote = '"'
    $line = $python + ' ' + $quote + $scriptFile + $quote
    $line += ' --out ' + $quote + $receiptFile + $quote + ' --quiet'
    if ($checkOnly) { $line += ' --check-only' }
    $limit = [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' 1800))
    $limit = [math]::Max(120, $limit)

    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $code = Invoke-Captured -CommandLine $line -OutFile $logFile -TimeoutSeconds $limit -WorkingDirectory $outRoot
    $watch.Stop()
    $receipt = Read-JsonFile -Path $receiptFile
    $status = $(if ($code -eq 124) { 'timeout' } elseif ($code -eq 0) { 'ok' } else { 'fail' })
    $summary = $(if ($null -ne $receipt) { [string](Get-Property $receipt 'summary' '') } else { '' })
    if (-not $summary) { $summary = ('browser install exit ' + $code) }
    return [ordered]@{
        status    = $status
        summary   = ('browser -> ' + $status + ': ' + $summary)
        detail    = [ordered]@{
            python    = $python
            check_only = $checkOnly
            outdir    = $outRoot
            seconds   = [math]::Round($watch.Elapsed.TotalSeconds, 1)
            exit_code = $code
            command   = $line
            receipt   = $receipt
        }
        logs_tail = @(Get-Tail -Path $logFile -Count 40)
    }
}

function Invoke-JobKrea2 {
    param($JobArgs)
    $action = [string](Get-Property $JobArgs 'action' 'survey')
    if (@('survey', 'weights', 'sample', 'experiments', 'loras', 'package', 'west8_package') -notcontains $action) {
        return [ordered]@{ status = 'unsupported'; summary = 'krea2: action must be survey, weights, sample, experiments, loras, package or west8_package' }
    }
    if ($action -eq 'west8_package') {
        $python = Get-ComicPython
        $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'package_krea2_west8.py'
        if (-not $python -or -not (Test-Path -LiteralPath $scriptFile)) {
            return [ordered]@{ status = 'unsupported'; summary = 'krea2: Python or West-Trail package script missing' }
        }
        $outRoot = Join-Path (Join-Path (Join-Path $RepoPath 'results') 'cgmd\krea2') 'west8_delivery'
        New-Item -ItemType Directory -Path $outRoot -Force | Out-Null
        $receiptFile = Join-Path $outRoot 'receipt.json'
        $logFile = Join-Path $script:StateDir ('krea2-west8-package-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
        $line = $python + ' "' + $scriptFile + '" --repo "' + $RepoPath + '" --out "' + $receiptFile + '"'
        $limit = [math]::Max(120, [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' 600)))
        $code = Invoke-Captured -CommandLine $line -OutFile $logFile -TimeoutSeconds $limit -WorkingDirectory $outRoot
        $receipt = Read-JsonFile -Path $receiptFile
        if ($null -ne $receipt) {
            $files = @(Get-Property $receipt 'files' @())
            if ($files.Count -gt 0) {
                $null = Invoke-Git -Directory $RepoPath -GitArgs (@('add', '-f', '--') + $files)
            }
        }
        $status = $(if ($code -eq 124) { 'timeout' } elseif ($code -eq 0) { 'ok' } else { 'fail' })
        $summary = 'krea2 west8_package -> ' + $status
        if ($null -ne $receipt) {
            $receiptSummary = [string](Get-Property $receipt 'summary' '')
            if ($receiptSummary) { $summary += ': ' + $receiptSummary }
        }
        return [ordered]@{ status = $status; summary = $summary; detail = [ordered]@{ receipt = $receipt; exit_code = $code; outdir = $outRoot }; logs_tail = @(Get-Tail -Path $logFile -Count 40) }
    }
    if ($action -eq 'package') {
        $packageDir = [string](Get-Property $JobArgs 'package_dir' '')
        if ($packageDir -notmatch '^\d{8}-\d{6}$') {
            return [ordered]@{ status = 'unsupported'; summary = 'krea2: package_dir must be a yyyymmdd-HHMMSS directory name' }
        }
        $resultRoot = [System.IO.Path]::GetFullPath((Join-Path (Join-Path (Join-Path $RepoPath 'results') 'cgmd\krea2') $packageDir))
        $mediaRoot = [System.IO.Path]::GetFullPath((Join-Path (Join-Path (Join-Path $RepoPath 'media') 'krea2') $packageDir))
        $receiptPath = Join-Path $resultRoot 'receipt.json'
        if (-not (Test-Path -LiteralPath $receiptPath -PathType Leaf)) {
            $resultDirs = @()
            $mediaDirs = @()
            $resultsBase = Join-Path (Join-Path (Join-Path $RepoPath 'results') 'cgmd') 'krea2'
            $mediaBase = Join-Path (Join-Path $RepoPath 'media') 'krea2'
            if (Test-Path -LiteralPath $resultsBase) {
                $resultDirs = @(Get-ChildItem -LiteralPath $resultsBase -Directory | ForEach-Object { $_.Name })
            }
            if (Test-Path -LiteralPath $mediaBase) {
                $mediaDirs = @(Get-ChildItem -LiteralPath $mediaBase -Directory | ForEach-Object { $_.Name })
            }
            $resultFiles = @()
            $mediaFiles = @()
            if (Test-Path -LiteralPath $resultRoot) {
                $resultFiles = @(Get-ChildItem -LiteralPath $resultRoot -File | ForEach-Object { $_.Name })
            }
            if (Test-Path -LiteralPath $mediaRoot) {
                $mediaFiles = @(Get-ChildItem -LiteralPath $mediaRoot -File | ForEach-Object { $_.Name })
            }
            return [ordered]@{
                status  = 'unsupported'
                summary = 'krea2: package_dir has no results receipt.json'
                detail  = [ordered]@{
                    package_dir = $packageDir
                    result_root = $resultRoot
                    media_root = $mediaRoot
                    result_dirs = $resultDirs
                    media_dirs = $mediaDirs
                    result_files = $resultFiles
                    media_files = $mediaFiles
                }
            }
        }
        $allowed = @('.png', '.jpg', '.jpeg', '.webp', '.json', '.md')
        $files = @()
        foreach ($root in @($resultRoot, $mediaRoot)) {
            if (Test-Path -LiteralPath $root) {
                $files += @(Get-ChildItem -LiteralPath $root -File | Where-Object { $allowed -contains $_.Extension.ToLowerInvariant() })
            }
        }
        $totalBytes = [long](($files | Measure-Object -Property Length -Sum).Sum)
        if ($files.Count -eq 0 -or $files.Count -gt 32 -or $totalBytes -gt 128MB) {
            return [ordered]@{ status = 'unsupported'; summary = ('krea2: package_dir exceeds bounds ({0} files, {1} bytes)' -f $files.Count, $totalBytes) }
        }
        $relFiles = @($files | ForEach-Object { $_.FullName.Substring($RepoPath.Length).TrimStart([char[]]@('\\', '/')) -replace '\\\\', '/' })
        # Copy the media outputs into the (tracked) results tree instead of
        # git-adding them here: `git add -f` of large binaries in this handler
        # wedged the worker twice, while the next 'worker report' commit
        # already carries everything under results/cgmd/krea2/<stamp>/.
        $samplesDir = Join-Path $resultRoot 'samples'
        $copied = @()
        try {
            if (-not (Test-Path -LiteralPath $samplesDir)) {
                New-Item -ItemType Directory -Path $samplesDir -Force | Out-Null
            }
            foreach ($file in $files) {
                if ($file.FullName.StartsWith($resultRoot, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $samplesDir $file.Name) -Force
                $copied += ('samples/' + $file.Name)
            }
        } catch {
            return [ordered]@{ status = 'fail'; summary = ('krea2: package copy failed: ' + $_.Exception.Message) }
        }
        return [ordered]@{
            status  = 'ok'
            summary = ('krea2 -> ok: packaged {0} file(s), {1} bytes from {2}' -f $files.Count, $totalBytes, $packageDir)
            detail  = [ordered]@{
                package_dir = $packageDir
                files       = $copied
                bytes       = $totalBytes
                note        = 'media copied into results/cgmd/krea2/<stamp>/samples; the next worker report commit carries them'
            }
        }
    }
    $python = Get-ComicPython
    $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'deploy_krea2.py'
    if (-not $python -or -not (Test-Path -LiteralPath $scriptFile)) {
        return [ordered]@{ status = 'unsupported'; summary = 'krea2: Python or script missing' }
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $outRoot = Join-Path (Join-Path (Join-Path $RepoPath 'results') 'cgmd\krea2') $stamp
    $mediaRoot = Join-Path (Join-Path $RepoPath 'media') ('krea2\' + $stamp)
    New-Item -ItemType Directory -Path $outRoot -Force | Out-Null
    if ($action -in @('sample', 'experiments')) {
        New-Item -ItemType Directory -Path $mediaRoot -Force | Out-Null
    }
    $receiptFile = Join-Path $outRoot 'receipt.json'
    $logFile = Join-Path $script:StateDir ('krea2-' + $stamp + '.log')
    $defaultLimit = $(if ($action -eq 'experiments') { 2400 } else { 1800 })
    $limit = [math]::Max(120, [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' $defaultLimit)))
    if ($action -eq 'sample') {
        $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'krea2_sample.py'
        $line = $python + ' "' + $scriptFile + '" --timeout ' + [string]([math]::Max(120, $limit - 240)) + ' --outdir "' + $mediaRoot + '" --out "' + $receiptFile + '"'
    } elseif ($action -eq 'experiments') {
        $spec = Get-Property $JobArgs 'spec' $null
        if ($null -eq $spec) {
            $specPath = [string](Get-Property $JobArgs 'spec_path' '')
            if ($specPath -match '^results/cgmd/krea2/specs/[A-Za-z0-9_.-]+\.json$') {
                $fullSpecPath = Join-Path $RepoPath ($specPath -replace '/', '\')
                if (Test-Path -LiteralPath $fullSpecPath -PathType Leaf) {
                    $spec = Read-JsonFile -Path $fullSpecPath
                }
            }
        }
        if ($null -eq $spec) {
            return [ordered]@{ status = 'unsupported'; summary = 'krea2: experiments needs args.spec or args.spec_path' }
        }
        $scriptFile = Join-Path (Join-Path $RepoPath 'skills\cgmd-hub\scripts') 'krea2_experiments.py'
        if (-not (Test-Path -LiteralPath $scriptFile)) {
            return [ordered]@{ status = 'unsupported'; summary = 'krea2: krea2_experiments.py is missing' }
        }
        $specFile = Join-Path $outRoot 'spec.json'
        [System.IO.File]::WriteAllText($specFile, ($spec | ConvertTo-Json -Depth 12 -Compress), (New-Object System.Text.UTF8Encoding($false)))
        $line = $python + ' "' + $scriptFile + '" --spec "' + $specFile + '" --timeout ' + [string]([math]::Max(120, $limit - 300)) + ' --outdir "' + $mediaRoot + '" --out "' + $receiptFile + '"'
    } elseif ($action -eq 'loras') {
        $scriptFile = Join-Path (Join-Path $RepoPath 'skills\\cgmd-hub\\scripts') 'krea2_loras.py'
        if (-not (Test-Path -LiteralPath $scriptFile)) {
            return [ordered]@{ status = 'unsupported'; summary = 'krea2: krea2_loras.py is missing' }
        }
        $sub = [string](Get-Property $JobArgs 'download' 'survey')
        if ($sub -eq '1' -or $sub -eq 'true') { $sub = 'download' } else { $sub = 'survey' }
        $line = $python + ' "' + $scriptFile + '" --action ' + $sub + ' --budget ' + [string]$limit + ' --out "' + $receiptFile + '"'
    } else {
        $line = $python + ' "' + $scriptFile + '" --action ' + $action + ' --budget ' + [string]$limit + ' --out "' + $receiptFile + '"'
    }
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $code = Invoke-Captured -CommandLine $line -OutFile $logFile -TimeoutSeconds $limit -WorkingDirectory $outRoot
    $watch.Stop()
    # Auto-carry the generated images: copy them into the tracked results
    # tree at generation time so the next 'worker report' commit brings them
    # into the branch without any later package step (and before any checkout
    # reset/clean can delete the untracked media copies).
    if ($action -in @('sample', 'experiments') -and (Test-Path -LiteralPath $mediaRoot)) {
        $samplesDir = Join-Path $outRoot 'samples'
        try {
            if (-not (Test-Path -LiteralPath $samplesDir)) {
                New-Item -ItemType Directory -Path $samplesDir -Force | Out-Null
            }
            Get-ChildItem -LiteralPath $mediaRoot -File | Where-Object { $_.Extension -in @('.png', '.jpg', '.jpeg', '.webp') } | ForEach-Object {
                Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $samplesDir $_.Name) -Force
            }
        } catch { }
    }
    $receipt = Read-JsonFile -Path $receiptFile
    $status = $(if ($code -eq 124) { 'timeout' } elseif ($code -eq 0) { 'ok' } else { 'fail' })
    $summary = 'krea2 ' + $action + ' -> ' + $status
    if ($null -ne $receipt) {
        $receiptSummary = [string](Get-Property $receipt 'summary' '')
        if ($receiptSummary) { $summary += ': ' + $receiptSummary }
    }
    return [ordered]@{ status = $status; summary = $summary; detail = [ordered]@{ receipt = $receipt; exit_code = $code; seconds = $watch.Elapsed.TotalSeconds; outdir = $outRoot; media_dir = $mediaRoot }; logs_tail = @(Get-Tail -Path $logFile -Count 40) }
}

function Invoke-JobPipeline {
    # The whole Martini 3 chain (structure -> martinize2 -> insane -> topology ->
    # EM -> eq -> production -> analysis) executed by the NATIVE Windows python
    # and the NATIVE gmx.exe.  WSL is never involved.  Heavy artefacts are
    # confined to run_root/<task> and small outputs to result_root/<task> so
    # nothing large can ever reach the repository or the legacy C: state.
    param($JobArgs)
    $runner = Join-Path $script:ScriptDir 'Invoke-CgmdPipeline.ps1'
    if (-not (Test-Path -LiteralPath $runner)) {
        return [ordered]@{ status = 'unsupported'; summary = 'Invoke-CgmdPipeline.ps1 is missing' }
    }
    $sequence = [string](Get-Property $JobArgs 'sequence' '')
    if (-not $sequence) {
        return [ordered]@{ status = 'unsupported'; summary = 'pipeline needs args.sequence (one-letter peptide)' }
    }
    $taskId = [string](Get-Property $JobArgs 'task_id' '')
    if (-not $taskId) { $taskId = 'cgmd-' + (Get-Date -Format 'yyyyMMdd-HHmmss') }
    # These values are interpolated into cmd.exe below. Restrict them before
    # constructing the command, including the task id used in local paths.
    $name = [string](Get-Property $JobArgs 'name' 'peptide')
    if ($sequence -notmatch '^[ACDEFGHIKLMNPQRSTVWY]+$' -or
        $taskId -notmatch '^[A-Za-z0-9_-]+$' -or $name -notmatch '^[A-Za-z0-9_. -]+$') {
        return [ordered]@{ status = 'unsupported'; summary = 'invalid pipeline sequence, task_id or name' }
    }
    foreach ($key in @('workdir', 'outdir')) {
        $value = [string](Get-Property $JobArgs $key '')
        if ($value -and $value -notmatch '^[A-Za-z0-9_ .:\\/-]+$') {
            return [ordered]@{ status = 'unsupported'; summary = ('invalid pipeline path: ' + $key) }
        }
    }
    $runRoot = Get-CgmdRoot -Name 'run_root' -Default 'F:\cgmd\runs'
    $resultRoot = Get-CgmdRoot -Name 'result_root' -Default 'F:\cgmd\results'
    $workdir = [string](Get-Property $JobArgs 'workdir' '')
    if (-not $workdir) { $workdir = Join-Path $runRoot $taskId }
    $workdir = Resolve-FullPath -Path $workdir
    $outdir = [string](Get-Property $JobArgs 'outdir' '')
    if (-not $outdir) { $outdir = Join-Path $resultRoot $taskId }
    $outdir = Resolve-FullPath -Path $outdir
    if (-not (Test-PathUnderRoot -Path $workdir -Root $runRoot)) {
        return [ordered]@{ status = 'unsupported'; summary = 'pipeline workdir must be under run_root' }
    }
    if (-not (Test-PathUnderRoot -Path $outdir -Root $resultRoot)) {
        return [ordered]@{ status = 'unsupported'; summary = 'pipeline outdir must be under result_root' }
    }
    foreach ($dir in @($workdir, $outdir)) {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
    $resultFile = Join-Path $outdir 'pipeline-result.json'
    $out = Join-Path $outdir 'mailbox-pipeline.log'
    $line = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $runner + '"'
    $line += ' -Sequence "' + $sequence + '"'
    $line += ' -Name "' + $name + '"'
    $line += ' -ProductionNs ' + [double](Get-Property $JobArgs 'production_ns' 100)
    $line += ' -EquilibrationNs ' + [double](Get-Property $JobArgs 'equilibration_ns' 10)
    $line += ' -GpuId ' + [int](Get-Property $JobArgs 'gpu_id' 0)
    $line += ' -TaskId "' + $taskId + '"'
    $line += ' -ResultFile "' + $resultFile + '"'
    if ($RepoPath) { $line += ' -RepoPath "' + $RepoPath + '"' }
    foreach ($pair in @(@('box_xy_nm', 'BoxXyNm'), @('box_z_nm', 'BoxZNm'),
                        @('maxh_hours', 'Maxh'), @('segment_ns', 'SegmentNs'))) {
        $value = Get-Property $JobArgs $pair[0] $null
        if ($null -ne $value) { $line += (' -' + $pair[1] + ' ' + [double]$value) }
    }
    $salt = Get-Property $JobArgs 'salt_M' $null
    if ($null -eq $salt) { $salt = Get-Property $JobArgs 'salt_m' $null }
    if ($null -ne $salt) { $line += (' -SaltM ' + [double]$salt) }
    $temperature = Get-Property $JobArgs 'temperature_K' $null
    if ($null -eq $temperature) { $temperature = Get-Property $JobArgs 'temperature_k' $null }
    if ($null -ne $temperature) { $line += (' -TemperatureK ' + [double]$temperature) }
    $lipids = Get-Property $JobArgs 'lipids' $null
    if ($null -ne $lipids) {
        if ($lipids -is [string]) {
            if ($lipids -notmatch '^[A-Za-z0-9_:., -]+$') {
                return [ordered]@{ status = 'unsupported'; summary = 'invalid lipid specification' }
            }
            $line += (' -Lipids "' + [string]$lipids + '"')
        } else {
            $pairs = @()
            foreach ($prop in $lipids.PSObject.Properties) {
                if ($prop.Name -notmatch '^[A-Za-z0-9_]+$') { return [ordered]@{ status = 'unsupported'; summary = 'invalid lipid name' } }
                $pairs += ($prop.Name + ':' + [double]$prop.Value)
            }
            if ($pairs.Count -gt 0) { $line += (' -Lipids "' + ($pairs -join ',') + '"') }
        }
    }
    $line += ' -WorkDir "' + $workdir + '"'
    $line += ' -OutDir "' + $outdir + '"'
    if ([bool](Get-Property $JobArgs 'install' $false)) { $line += ' -Install' }
    if ([bool](Get-Property $JobArgs 'no_fetch_ff' $false)) { $line += ' -NoFetchForcefield' }
    if ($script:Config) {
        $ff = [string](Get-Property $script:Config 'martini3_dir' '')
        if ($ff) { $line += ' -Martini3Dir "' + $ff + '"' }
        $gmxConfigured = [string](Get-Property $script:Config 'gmx_binary' '')
        if ($gmxConfigured) { $line += ' -Gmx "' + $gmxConfigured + '"' }
    }
    $requested = [int](Get-Property $JobArgs 'timeout_s' $MaxJobSeconds)
    $limit = [math]::Max(120, [math]::Min($MaxJobSeconds, $requested) - 60)
    $code = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds $limit -WorkingDirectory $workdir
    $answer = Read-JsonFile -Path $resultFile
    if ($null -eq $answer) {
        return [ordered]@{
            status    = $(if ($code -eq 124) { 'timeout' } else { 'fail' })
            summary   = ('pipeline runner exit {0} without a result file' -f $code)
            detail    = [ordered]@{ exit_code = $code; task_id = $taskId; runner = $runner; workdir = $workdir; outdir = $outdir }
            logs_tail = @(Get-Tail -Path $out -Count 40)
        }
    }
    $detail = Get-Property $answer 'detail' ([ordered]@{})
    try { $detail['exit_code'] = $code } catch { }
    return [ordered]@{
        status    = [string](Get-Property $answer 'status' 'fail')
        summary   = [string](Get-Property $answer 'summary' '')
        detail    = $detail
        logs_tail = @(Get-Property $answer 'logs_tail' @(Get-Tail -Path $out -Count 30))
    }
}

function Invoke-JobFiles {
    # Fixed-path F-drive operations.  This deliberately is not a generic file
    # API: the child script only surveys, copies one validated legacy prefix,
    # deploys the locked repository to F:\cgmd\0fuye, or performs a staged and
    # reversible watcher handover.
    param($JobArgs)
    $runner = Join-Path $script:ScriptDir 'Invoke-CgmdFiles.ps1'
    if (-not (Test-Path -LiteralPath $runner)) {
        return [ordered]@{ status = 'unsupported'; summary = 'Invoke-CgmdFiles.ps1 is missing' }
    }
    $action = ([string](Get-Property $JobArgs 'action' 'survey')).ToLowerInvariant()
    $allowedActions = @('survey', 'migrate', 'deploy', 'handover_stage',
                        'handover_enable', 'handover_rollback', 'status')
    if ($allowedActions -notcontains $action) {
        return [ordered]@{ status = 'unsupported'; summary = ('invalid files action: ' + $action) }
    }
    $taskId = [string](Get-Property $JobArgs 'task_id' 'legacy-cgmd-100ns-20261030')
    $sourcePrefix = [string](Get-Property $JobArgs 'source_prefix' 'cgmd_100ns')
    $requestedBranch = [string](Get-Property $JobArgs 'branch' $Branch)
    $confirmText = [string](Get-Property $JobArgs 'confirm' '')
    $oldTaskName = [string](Get-Property $JobArgs 'old_task_name' '')
    $newTaskName = [string](Get-Property $JobArgs 'new_task_name' '')
    if ($taskId -notmatch '^[A-Za-z0-9_-]+$' -or
        $sourcePrefix -notmatch '^[A-Za-z0-9_.-]+$' -or
        ($requestedBranch -and ($requestedBranch -notmatch '^[A-Za-z0-9_./-]+$' -or
         $requestedBranch.Contains('..') -or $requestedBranch.StartsWith('-'))) -or
        ($confirmText -and $confirmText -notmatch '^[A-Za-z0-9_ -]+$') -or
        ($oldTaskName -and $oldTaskName -notmatch '^[A-Za-z0-9_ -]+$') -or
        ($newTaskName -and $newTaskName -notmatch '^[A-Za-z0-9_ -]+$')) {
        return [ordered]@{ status = 'unsupported'; summary = 'invalid files task_id, source_prefix, branch, confirmation or task name' }
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $resultFile = Join-Path $script:StateDir ('files-' + $stamp + '.json')
    $out = Join-Path $script:StateDir ('mailbox-files-' + $stamp + '.log')
    $line = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $runner + '"'
    $line += ' -Action "' + $action + '"'
    $line += ' -TaskId "' + $taskId + '"'
    $line += ' -SourcePrefix "' + $sourcePrefix + '"'
    $line += ' -ResultFile "' + $resultFile + '" -Quiet'
    if ($RepoPath) { $line += ' -RepoPath "' + $RepoPath + '"' }
    if ($requestedBranch) { $line += ' -Branch "' + $requestedBranch + '"' }
    $configFile = Get-HubConfigPath
    if ($configFile) { $line += ' -ConfigPath "' + $configFile + '"' }
    if ($confirmText) { $line += ' -ConfirmText "' + $confirmText + '"' }
    if ($oldTaskName) { $line += ' -OldTaskName "' + $oldTaskName + '"' }
    if ($newTaskName) { $line += ' -NewTaskName "' + $newTaskName + '"' }
    if ([bool](Get-Property $JobArgs 'copy_credentials' $false)) { $line += ' -CopyCredentials' }
    $limit = [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' 1800))
    $code = Invoke-Captured -CommandLine $line -OutFile $out -TimeoutSeconds $limit -WorkingDirectory $script:StateDir
    $answer = Read-JsonFile -Path $resultFile
    if ($null -eq $answer) {
        return [ordered]@{
            status    = $(if ($code -eq 124) { 'timeout' } else { 'fail' })
            summary   = ('files runner exit {0} without a result file' -f $code)
            detail    = [ordered]@{ exit_code = $code; action = $action; task_id = $taskId; runner = $runner }
            logs_tail = @(Get-Tail -Path $out -Count 40)
        }
    }
    $detail = Get-Property $answer 'detail' ([ordered]@{})
    try { $detail['exit_code'] = $code } catch { }
    return [ordered]@{
        status    = [string](Get-Property $answer 'status' 'fail')
        summary   = [string](Get-Property $answer 'summary' '')
        detail    = $detail
        logs_tail = @(Get-Property $answer 'logs_tail' @(Get-Tail -Path $out -Count 30))
    }
}

function Get-FileHashShort {
    param([string]$Path)
    if (-not $Path -or -not (Test-Path -LiteralPath $Path)) { return '' }
    try {
        return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.Substring(0, 12).ToLower()
    } catch { return '' }
}

function Find-DeskRoot {
    # Where Arena Desk is actually deployed (any drive - this box has no E:).
    $candidates = @()
    if ($script:Config) {
        $configured = [string](Get-Property $script:Config 'desk_root' '')
        if ($configured) { $candidates += $configured }
    }
    foreach ($drv in @('C:\', 'D:\', 'E:\', 'F:\', 'G:\')) {
        if (-not (Test-Path -LiteralPath $drv)) { continue }
        $candidates += (Join-Path $drv '0apps\ArenaDesk')
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath (Join-Path $candidate 'server.py')) { return $candidate }
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return ''
}

function Invoke-JobDeskdiag {
    # Ground truth, not inference: what is on disk, what is served, and whether
    # the boot animation task exists.  Every "the desk is still broken" report so
    # far came from comparing the repo against something nobody measured.
    $repoPanel = Join-Path $RepoPath 'code\panel'
    $deskRoot = Find-DeskRoot
    $files = @('index.html', 'app.js', 'style.css', 'server.py', 'desktop_ops.py')
    $drift = @()
    $rows = [ordered]@{}
    foreach ($name in $files) {
        $repoPath = Join-Path $repoPanel $name
        $deskPath = ''
        if ($deskRoot) { $deskPath = Join-Path $deskRoot $name }
        $repoHash = Get-FileHashShort -Path $repoPath
        $deskHash = Get-FileHashShort -Path $deskPath
        $rows[$name] = [ordered]@{
            repo = $repoHash
            desk = $deskHash
            same = ($repoHash -ne '' -and $repoHash -eq $deskHash)
            desk_path = $deskPath
        }
        if ($repoHash -and $deskHash -and $repoHash -ne $deskHash) { $drift += $name }
        if ($repoHash -and -not $deskHash) { $drift += ($name + ' (missing)') }
    }

    # what the browser is actually being served right now
    $served = [ordered]@{ ok = $false; has_boot_fallback = $false; has_boot_fallback_css = $false;
                          has_app_js_fallback = $false; bytes = 0; status = 0 }
    try {
        $response = Invoke-WebRequest -Uri 'http://127.0.0.1:18765/' -TimeoutSec 8 -UseBasicParsing -ErrorAction Stop
        $body = [string]$response.Content
        $served['ok'] = $true
        $served['status'] = [int]$response.StatusCode
        $served['bytes'] = $body.Length
        $served['has_boot_fallback'] = ($body -match 'id="boot-fallback"')
        $js = ''
        try {
            $js = [string](Invoke-WebRequest -Uri 'http://127.0.0.1:18765/app.js' -TimeoutSec 8 -UseBasicParsing -ErrorAction Stop).Content
        } catch { }
        $served['has_app_js_fallback'] = ($js -match 'showBootFallback')
        $css = ''
        try {
            $css = [string](Invoke-WebRequest -Uri 'http://127.0.0.1:18765/style.css' -TimeoutSec 8 -UseBasicParsing -ErrorAction Stop).Content
        } catch { }
        $served['has_boot_fallback_css'] = ($css -match 'dsvs-boot-fallback')
    } catch {
        $served['error'] = $_.Exception.Message
    }

    # the clips the overlay wants, on disk
    $clips = [ordered]@{}
    foreach ($clip in @('dsh-boot.mp4', 'dsh-bg.mp4', 'boot-mascot.jpg', 'wallpaper-anime.jpg')) {
        $here = Join-Path $repoPanel ('assets\' + $clip)
        $there = ''
        if ($deskRoot) { $there = Join-Path $deskRoot ('assets\' + $clip) }
        $clips[$clip] = [ordered]@{
            repo = (Test-Path -LiteralPath $here)
            desk = $(if ($there) { Test-Path -LiteralPath $there } else { $false })
        }
    }

    # boot animation plumbing: the scheduled tasks and the preference file
    $tasks = @(Get-DesktopTasks)

    # A locked or disconnected console explains a hidden browser window, and a
    # hidden window is why an animation can look like "nothing happened".
    $session = [ordered]@{ user = $env:USERNAME; session_id = 0; locked = $false; logonui = $false }
    try { $session['session_id'] = (Get-Process -Id $PID).SessionId } catch { }
    try {
        $logon = @(Get-Process -Name 'LogonUI' -ErrorAction SilentlyContinue)
        $session['logonui'] = ($logon.Count -gt 0)
        $session['locked'] = ($logon.Count -gt 0)
    } catch { }

    $appearance = $null
    $bootAck = $null
    if ($deskRoot) {
        $appearance = Read-JsonFile -Path (Join-Path $deskRoot 'data\appearance.json')
        # the page posts here when the overlay closes; "mode" is the reason tag,
        # which tells us whether the video, the fallback or nothing played.
        $bootAck = Read-JsonFile -Path (Join-Path $deskRoot 'data\boot-ack.json')
    }

    $status = 'ok'
    if ($drift.Count -gt 0) { $status = 'drift' }
    elseif (-not $served['ok']) { $status = 'offline' }
    elseif (-not $served['has_boot_fallback']) { $status = 'stale-panel' }

    $summary = ('desk {0} | drift {1} | served boot-fallback {2} | tasks {3}' -f
        $deskRoot, $drift.Count, $served['has_boot_fallback'],
        (@($tasks | Where-Object { $_['exists'] }).Count))
    return [ordered]@{
        status  = $status
        summary = $summary
        detail  = [ordered]@{
            repo_panel   = $repoPanel
            desk_root    = $deskRoot
            files        = $rows
            drift        = $drift
            served       = $served
            clips        = $clips
            tasks        = $tasks
            appearance   = $appearance
            boot_ack     = $bootAck
            session      = $session
            peer_repos   = @(Get-Property $script:Config 'peer_repos' @())
            peers        = @(Get-Property (Read-JsonFile -Path $script:LastPath) 'peers' @())
        }
    }
}

function Get-DesktopTasks {
    param([string[]]$Names = @('arena-desk-boot-demo', 'arena-desk-open', 'arena-desk-open-manual', 'arena-desk-panel'))
    $rows = @()
    foreach ($name in $Names) {
        $row = [ordered]@{
            name = $name; exists = $false; state = ''; last_result = ''; last_run = ''
            triggers = @(); actions = @()
        }
        $task = $null
        try { $task = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop } catch { $task = $null }
        if ($null -ne $task) {
            $row['exists'] = $true
            $row['state'] = [string]$task.State
            foreach ($t in @($task.Triggers)) {
                $row['triggers'] += $(if ($t.CimClass.CimClassName) { $t.CimClass.CimClassName } else { '?' })
            }
            foreach ($a in @($task.Actions)) {
                $row['actions'] += ([string]$a.Execute + ' ' + [string]$a.Arguments).Trim()
            }
            try {
                $info = Get-ScheduledTaskInfo -TaskName $name -TaskPath '\' -ErrorAction Stop
                $row['last_result'] = [string]$info.LastTaskResult
                $row['last_run'] = $(if ($info.LastRunTime -and $info.LastRunTime.Year -gt 2000) {
                                        ([datetime]$info.LastRunTime).ToString('yyyy-MM-dd HH:mm:ss') } else { '' })
            } catch { }
        }
        $rows += $row
    }
    return $rows
}

function Invoke-JobDeskfix {
    # Repair the desktop-side plumbing end to end, from here, with no human.
    # 0) optionally record which other repositories this desk should serve;
    # 1) the boot animation task needs an AtLogOn trigger (it had none);
    # 2) only one task may open a window at logon, or two windows appear;
    # 3) the panel has to be running before any window opens;
    # 4) finally launch the animation so the result is visible immediately.
    param($JobArgs)
    $deskRoot = Find-DeskRoot
    $notes = @()
    $actualBranch = ''
    $actualHead = ''
    $branchSwitchOk = $false
    $peerValue = Get-Property $JobArgs 'peer_repos' $null
    if ($null -ne $peerValue) {
        try {
            $list = @()
            foreach ($item in @($peerValue)) {
                $text = ([string]$item).Trim()
                if ($text) { $list += $text }
            }
            $cfgPath = Set-HubConfigValue -Name 'peer_repos' -Value $list
            $script:Config = Read-JsonFile -Path $cfgPath
            $notes += ('peer_repos -> ' + ($list -join ', ') + ' in ' + $cfgPath)
        } catch {
            $notes += ('peer_repos write failed: ' + $_.Exception.Message)
        }
    }
    # --- 0b. move the whole hub onto another branch, from here -------------
    # This is how a new session gets its freshly merged code live on the desk
    # without anyone typing on the workstation: write the branch into the local
    # config, then fetch + checkout + reset so the very next poll cycle runs the
    # new scripts (Invoke-CgmdPoll.ps1 calls this file by path every cycle).
    $branchValue = [string](Get-Property $JobArgs 'branch' '')
    if ($branchValue) {
        try {
            $cfgPath = Set-HubConfigValue -Name 'branch' -Value $branchValue
            $script:Config = Read-JsonFile -Path $cfgPath
            $notes += ('branch -> ' + $branchValue + ' in ' + $cfgPath)
            $branchSpec = '+refs/heads/{0}:refs/remotes/origin/{0}' -f $branchValue
            $fetch = Invoke-Git -Directory $RepoPath -GitArgs @('fetch', '--quiet', '--no-tags', 'origin', $branchSpec)
            if ($fetch.Code -ne 0) {
                $notes += ('branch fetch failed: ' + ([string]$fetch.Output).Trim().Substring(0, [math]::Min(200, ([string]$fetch.Output).Trim().Length)))
            } else {
                $checkout = Invoke-Git -Directory $RepoPath -GitArgs @('checkout', '--quiet', '--force', $branchValue)
                if ($checkout.Code -ne 0) {
                    $notes += ('branch checkout failed; refusing to reset the current branch: ' + ([string]$checkout.Output).Trim())
                } else {
                    $reset = Invoke-Git -Directory $RepoPath -GitArgs @('reset', '--hard', ('origin/' + $branchValue))
                    if ($reset.Code -eq 0) {
                        $head = Invoke-Git -Directory $RepoPath -GitArgs @('rev-parse', '--short', 'HEAD')
                        $actualHead = ([string]$head.Output).Trim()
                        $current = Invoke-Git -Directory $RepoPath -GitArgs @('rev-parse', '--abbrev-ref', 'HEAD')
                        $actualBranch = ([string]$current.Output).Trim()
                        $branchSwitchOk = ($current.Code -eq 0 -and $actualBranch -eq $branchValue)
                        $notes += ('checkout reset to origin/' + $branchValue + ' @ ' + $actualHead + '; HEAD branch=' + $actualBranch)
                        if ($branchSwitchOk) { $script:Branch = $branchValue }
                    } else {
                        $notes += ('branch reset failed: ' + ([string]$reset.Output).Trim())
                    }
                }
            }
        } catch {
            $notes += ('branch switch failed: ' + $_.Exception.Message)
        }
    }
    if (-not $deskRoot) {
        return [ordered]@{ status = 'fail'; summary = 'Arena Desk is not deployed on any drive'; detail = [ordered]@{
            branch = [string](Get-Property $script:Config 'branch' $Branch); git_branch = $actualBranch; git_head = $actualHead;
            branch_switch_ok = $branchSwitchOk; notes = $notes
        } }
    }
    $exePath = Join-Path $deskRoot 'ArenaDesk.exe'
    if (-not (Test-Path -LiteralPath $exePath)) {
        $notes += 'ArenaDesk.exe missing, falling back to launch_panel.ps1'
    }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 0) -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

    # --- the boot animation owns the logon trigger -------------------------
    $bootRegistered = $false
    if (Test-Path -LiteralPath $exePath) {
        try {
            $bootAction = New-ScheduledTaskAction -Execute $exePath -Argument '--boot' -WorkingDirectory $deskRoot
            Register-ScheduledTask -TaskName 'arena-desk-boot-demo' -TaskPath '\' -Action $bootAction `
                -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
            $bootRegistered = $true
            $notes += 'arena-desk-boot-demo re-registered WITH an AtLogOn trigger'
        } catch {
            $notes += ('boot-demo registration failed: ' + $_.Exception.Message)
        }
        # a second window at logon would be noise
        try {
            $openTask = Get-ScheduledTask -TaskName 'arena-desk-open' -TaskPath '\' -ErrorAction SilentlyContinue
            if ($openTask) {
                Disable-ScheduledTask -TaskName 'arena-desk-open' -TaskPath '\' -ErrorAction SilentlyContinue | Out-Null
                $notes += 'arena-desk-open disabled at logon (the animation task opens the window instead)'
            }
            $openAction = New-ScheduledTaskAction -Execute $exePath -WorkingDirectory $deskRoot
            Register-ScheduledTask -TaskName 'arena-desk-open-manual' -TaskPath '\' -Action $openAction `
                -Principal $principal -Settings $settings -Force | Out-Null
            $notes += 'arena-desk-open-manual registered (no trigger, for "skip the animation")'
        } catch {
            $notes += ('open-manual registration failed: ' + $_.Exception.Message)
        }
    } else {
        $launcher = Join-Path $deskRoot 'launch_panel.ps1'
        if (Test-Path -LiteralPath $launcher) {
            $args = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $launcher + '"'
            try {
                $openAction = New-ScheduledTaskAction -Execute $ps -Argument $args -WorkingDirectory $deskRoot
                Register-ScheduledTask -TaskName 'arena-desk-open' -TaskPath '\' -Action $openAction `
                    -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
                $bootRegistered = $true
                $notes += 'no exe: arena-desk-open re-registered with the AtLogOn trigger'
            } catch {
                $notes += ('open registration failed: ' + $_.Exception.Message)
            }
        }
    }

    # --- the panel must be alive before the window opens -------------------
    $panelUp = $false
    try {
        $probe = Invoke-WebRequest -Uri 'http://127.0.0.1:18765/api/state' -TimeoutSec 6 -UseBasicParsing -ErrorAction Stop
        $panelUp = ($probe.StatusCode -eq 200)
    } catch { $panelUp = $false }
    if (-not $panelUp) {
        $notes += 'panel was down, starting it'
        $null = Restart-Panel -DeskRoot $deskRoot
        try {
            $probe = Invoke-WebRequest -Uri 'http://127.0.0.1:18765/api/state' -TimeoutSec 6 -UseBasicParsing -ErrorAction Stop
            $panelUp = ($probe.StatusCode -eq 200)
        } catch { $panelUp = $false }
    }

    # --- the whole machine, not just the desk: one pass of the watchdog -----
    # deskfix is what a remote session sends when the desk looks wrong, so it has
    # to repair everything a dead-looking desk can be missing: the 60 s poll task,
    # the 5 min watchdog task, the sleep settings that silence a healthy machine,
    # and a stale poll lock.  Invoke-CgmdWatchdog.ps1 owns all of that; calling it
    # here keeps one implementation and one report (results/status/desk_selfheal.json).
    $selfHeal = $null
    $watchdog = Join-Path $script:ScriptDir 'Invoke-CgmdWatchdog.ps1'
    if (Test-Path -LiteralPath $watchdog) {
        try {
            $out = Join-Path $script:StateDir 'deskfix-selfheal.log'
            $code = Invoke-Captured -CommandLine ('powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $watchdog + '" -Force -Quiet') -OutFile $out -TimeoutSeconds 600
            $stateFile = Join-Path $script:StateDir 'watchdog-state.json'
            $selfHeal = Read-JsonFile -Path $stateFile
            $notes += ('self-heal pass exit ' + $code + ' -> ' + [string](Get-Property $selfHeal 'status' 'unknown') +
                       ' (repaired: ' + ((@(@(Get-Property $selfHeal 'repaired' @()) | ForEach-Object { [string]$_ })) -join ',') + ')')
        } catch {
            $notes += ('self-heal pass failed: ' + $_.Exception.Message)
        }
    } else {
        $notes += 'Invoke-CgmdWatchdog.ps1 missing, skipped the self-heal pass'
    }

    # --- show the animation now, so "did it work" is answerable ------------
    $launched = $false
    if ($bootRegistered -and $panelUp) {
        try {
            Start-ScheduledTask -TaskName 'arena-desk-boot-demo' -TaskPath '\' -ErrorAction Stop
            $launched = $true
            $notes += 'arena-desk-boot-demo started now'
        } catch {
            try {
                & schtasks.exe /Run /TN 'arena-desk-boot-demo' | Out-Null
                $launched = ($LASTEXITCODE -eq 0)
                if ($launched) { $notes += 'arena-desk-boot-demo started now (schtasks)' }
            } catch { }
        }
    }
    Start-Sleep -Seconds 3
    $tasks = Get-DesktopTasks
    $boot = @($tasks | Where-Object { $_['name'] -eq 'arena-desk-boot-demo' })[0]
    $summary = ('panel {0} | boot task trigger {1} | launched {2} | self-heal {3} | branch {4}' -f
        $(if ($panelUp) { 'up' } else { 'DOWN' }), @($boot['triggers']).Count, $launched,
        [string](Get-Property $selfHeal 'status' 'not-run'),
        [string](Get-Property $script:Config 'branch' $Branch))
    $status = 'ok'
    if ($branchValue -and -not $branchSwitchOk) { $status = 'fail'; $notes += 'requested branch switch not confirmed from git HEAD' }
    elseif (-not $panelUp) { $status = 'fail' }
    elseif (-not $bootRegistered -or @($boot['triggers']).Count -eq 0) { $status = 'fail' }
    elseif (-not $launched) { $status = 'warn' }
    return [ordered]@{
        status  = $status
        summary = $summary
        detail  = [ordered]@{
            desk_root = $deskRoot
            panel_up  = $panelUp
            launched  = $launched
            panel_attempts = @($script:PanelAttempts)
            selfheal  = $selfHeal
            peer_repos = @(Get-Property $script:Config 'peer_repos' @())
            branch    = [string](Get-Property $script:Config 'branch' $Branch)
            git_branch = $actualBranch
            git_head = $actualHead
            branch_switch_ok = $branchSwitchOk
            tasks     = $tasks
            notes     = $notes
        }
    }
}

function Invoke-JobShell {
    param($JobArgs)
    if (-not $AllowShell) {
        return [ordered]@{ status = 'unsupported'
                           summary = 'shell jobs are disabled; start Invoke-CgmdMailbox.ps1 with -AllowShell' }
    }
    $command = [string](Get-Property $JobArgs 'command' '')
    if (-not $command) { return [ordered]@{ status = 'unsupported'; summary = 'shell needs args.command' } }
    $out = Join-Path $script:StateDir ('shell-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    $limit = [math]::Min($MaxJobSeconds, [int](Get-Property $JobArgs 'timeout_s' 300))
    $code = Invoke-Captured -CommandLine $command -OutFile $out -TimeoutSeconds $limit
    return [ordered]@{
        status    = $(if ($code -eq 0) { 'ok' } else { 'fail' })
        summary   = 'shell exit ' + $code
        detail    = [ordered]@{ exit_code = $code; command = $command }
        logs_tail = @(Get-Tail -Path $out -Count 40)
    }
}

function Invoke-Job {
    param($Request)
    $kind = [string](Get-Property $Request 'kind' 'ping')
    $jobArgs = Get-Property $Request 'args' $null
    $requested = [int](Get-Property $Request 'timeout_s' 900)
    $script:MaxJobSeconds = $script:MailboxJobCeiling
    if ($requested -gt 0) { $script:MaxJobSeconds = [math]::Min($script:MailboxJobCeiling, $requested) }
    Write-Log ('job kind=' + $kind)
    switch ($kind) {
        'ping'      { return Invoke-JobPing }
        'selfcheck' { return Invoke-JobSelfcheck }
        'sync'      { return Invoke-JobSync -JobArgs $jobArgs }
        'smoke'     { return Invoke-JobSmoke -JobArgs $jobArgs }
        'gmx'       { return Invoke-JobGmx -JobArgs $jobArgs }
        'deskdiag'  { return Invoke-JobDeskdiag }
        'deskfix'   { return Invoke-JobDeskfix -JobArgs $jobArgs }
        'shell'     { return Invoke-JobShell -JobArgs $jobArgs }
        'pipeline'  { return Invoke-JobPipeline -JobArgs $jobArgs }
        'comic'     { return Invoke-JobComic -JobArgs $jobArgs }
        'douyin'    { return Invoke-JobDouyin -JobArgs $jobArgs }
        'browser'   { return Invoke-JobBrowser -JobArgs $jobArgs }
        'krea2'     { return Invoke-JobKrea2 -JobArgs $jobArgs }
        'video'     { return Invoke-JobVideo -JobArgs $jobArgs }
        'toonflow'  { return Invoke-JobToonflow -JobArgs $jobArgs }
        'comfy'     { return Invoke-JobComfy -JobArgs $jobArgs }
        'files'     { return Invoke-JobFiles -JobArgs $jobArgs }
        default     { return [ordered]@{ status = 'unsupported'; summary = ('unknown kind: ' + $kind) } }
    }
}

function Invoke-TargetRecoveryJob {
    # Recovery is an explicit, exact job: it must not scan all peer branches,
    # queue a self-test, or execute any kind other than the validated deskfix.
    param([string]$TargetBranch, [string]$TargetJob, [string]$OutboxDir, $Ledger)
    $answerPath = Join-Path $OutboxDir ($TargetJob + '.json')
    if (Test-Path -LiteralPath $answerPath) {
        $script:TargetReceipt = Read-JsonFile -Path $answerPath
        if ($null -ne $script:TargetReceipt) { return $null }
    }
    $tracking = 'origin/' + $TargetBranch
    $spec = '+refs/heads/{0}:refs/remotes/origin/{0}' -f $TargetBranch
    $fetch = Invoke-Git -Directory $RepoPath -GitArgs @('fetch', '--quiet', '--no-tags', 'origin', $spec)
    if ($fetch.Code -ne 0) { throw ('target branch fetch failed: ' + $fetch.Output) }
    $path = $tracking + ':inbox/' + $TargetJob + '.json'
    $raw = Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('show', $path) -TimeoutSeconds 30
    if ($raw.Code -ne 0) { throw ('existing target job not found: ' + $path) }
    $request = $null
    try { $request = $raw.Output | ConvertFrom-Json -ErrorAction Stop } catch { throw 'existing target job is not JSON' }
    if ($request.schema -ne 'cgmd.mailbox.request.v1' -or $request.id -ne $TargetJob -or
        $request.kind -ne 'deskfix' -or $request.args.branch -ne $TargetBranch) {
        throw 'existing target job is not the expected deskfix branch switch; refusing to run'
    }
    $started = Get-Date
    $outcome = $null
    try { $outcome = Invoke-Job -Request $request } catch {
        $outcome = [ordered]@{ status = 'error'; summary = ('target job crashed: ' + $_.Exception.Message) }
    }
    $finished = Get-Date
    $answer = [ordered]@{
        schema = 'cgmd.mailbox.result.v1'; id = $TargetJob; kind = 'deskfix'
        status = [string](Get-Property $outcome 'status' 'error')
        summary = [string](Get-Property $outcome 'summary' '')
        detail = Get-Property $outcome 'detail' $null
        logs_tail = @(Get-Property $outcome 'logs_tail' @())
        note = [string](Get-Property $request 'note' '')
        requested_by = [string](Get-Property $request 'from' 'unknown')
        peer = $TargetBranch; worker = $env:COMPUTERNAME
        started_at = $started.ToUniversalTime().AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
        finished_at = $finished.ToUniversalTime().AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
        seconds = [math]::Round(($finished - $started).TotalSeconds, 2)
    }
    Write-JsonFile -Path $answerPath -Data $answer
    $script:TargetReceipt = $answer
    $hubRequest = Join-Path (Join-Path $script:Worktree 'inbox') ($TargetJob + '.json')
    if (Test-Path -LiteralPath $hubRequest) { Remove-Item -LiteralPath $hubRequest -Force -ErrorAction SilentlyContinue }
    if ($null -ne $Ledger) {
        $Ledger[$TargetJob] = [ordered]@{ kind = 'deskfix'; status = $answer.status; finished_at = $answer.finished_at; summary = $answer.summary }
    }
    Write-Log ('target job {0} -> {1}: {2}' -f $TargetJob, $answer.status, $answer.summary)
    return $answer
}

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
$jobs = @()
$requests = @()
$attempts = [ordered]@{}
$mailboxState = 'ran'
$queuedCount = 0
$script:InitNote = ''
$branchCreated = $false
$targetMode = [bool]($TargetBranch -or $TargetJob)
$targetInvalid = $targetMode -and ($TargetBranch -notmatch '^arena/[A-Za-z0-9._/-]+$' -or $TargetJob -notmatch '^[A-Za-z0-9_-]+$')
try {
    if ($targetInvalid) { throw 'target recovery requires a valid arena branch and exact job ID' }
    $cfg = Get-HubConfig
    $script:Config = $cfg
    if (-not $RepoPath) { $RepoPath = [string](Get-Property $cfg 'repo_path' $script:HubRoot) }
    if (-not $Branch) { $Branch = [string](Get-Property $cfg 'branch' '') }
    if (-not $Ref) { $Ref = [string](Get-Property $cfg 'mailbox_ref' 'hub/mailbox') }
    if (-not $Branch) {
        $head = Invoke-Git -Directory $RepoPath -GitArgs @('rev-parse', '--abbrev-ref', 'HEAD')
        if ($head.Code -eq 0) { $Branch = $head.Output.Trim() }
    }
    $repoMailbox = [string](Get-Property $cfg 'mailbox_enabled' $true)
    if (-not $AllowShell) { $AllowShell = [bool](Get-Property $cfg 'allow_shell' $false) }

    if (-not $repoMailbox) {
        $mailboxState = 'disabled'
        Write-Log 'mailbox disabled in the config'
    } elseif (-not (Initialize-Mailbox)) {
        if ($targetMode) {
            $mailboxState = 'no-branch'
            $script:InitNote = 'targeted recovery refused to create or rebuild the mailbox branch'
        } elseif (-not (Get-MailboxBranchExists)) {
            Write-Log 'mailbox branch does not exist on origin yet, creating it'
            $created = New-MailboxBranch
            $branchCreated = [bool]$created
            if ($created -and (Initialize-Mailbox)) { $mailboxState = 'created' } else { $mailboxState = 'no-branch' }
        } else {
            # The branch exists but cannot be checked out here: the first
            # attempt wrote a file called "README.md" plus a CR, which Windows
            # cannot create ("invalid path 'README.md?'").  When nothing has
            # been queued yet, rebuild the branch cleanly; a queue with real
            # work in it is never force-pushed.
            $tree = Invoke-Git -Directory $RepoPath -GitArgs @('ls-tree', '-r', '--name-only', ('origin/' + $Ref))
            $work = @(($tree.Output -split "`r?`n") | Where-Object { $_ -match '^(inbox|outbox)/' })
            if ($work.Count -eq 0) {
                Write-Log 'mailbox branch exists but cannot be checked out and is empty, rebuilding it'
                if (New-MailboxBranch -Force) {
                    $branchCreated = $true
                    # Initialize-Mailbox re-fetches, so the tracking ref follows
                    # the rebuilt branch on its own.
                    if (Initialize-Mailbox) { $mailboxState = 'repaired' }
                }
            }
            if ($mailboxState -ne 'repaired') {
                $script:InitNote = $script:InitNote + ' | existing branch unusable (' + $work.Count + ' queued items)'
                $mailboxState = 'no-branch'
            }
        }
        if ($mailboxState -eq 'no-branch') { Write-Log 'mailbox unavailable this cycle' }
    }
    if ($mailboxState -eq 'created' -or $mailboxState -eq 'repaired') {
        $createdInbox = Join-Path $script:Worktree 'inbox'
        if (-not (Test-Path -LiteralPath $createdInbox)) {
            New-Item -ItemType Directory -Path $createdInbox -Force | Out-Null
        }
        $null = Add-SelfTestRequest
        $null = Publish-MailboxChanges -Message 'mailbox: open the queue [desktop hub]'
        $mailboxState = 'ran'
    }
    if ($mailboxState -eq 'ran') {
        $inboxDir = Join-Path $script:Worktree 'inbox'
        $outboxDir = Join-Path $script:Worktree 'outbox'
        if (-not (Test-Path -LiteralPath $outboxDir)) {
            New-Item -ItemType Directory -Path $outboxDir -Force | Out-Null
        }
        if (-not $targetMode -and (Repair-MailboxLayout)) {
            $null = Publish-MailboxChanges -Message 'mailbox: repair layout [desktop hub]'
        }
        # weekly proof that the bus works, queued by the desk itself
        if (-not $targetMode) { $null = Add-SelfTestRequest }
        $requests = @()
        if (-not $targetMode -and (Test-Path -LiteralPath $inboxDir)) {
            $requests = @(Get-ChildItem -LiteralPath $inboxDir -Filter '*.json' -File -ErrorAction SilentlyContinue |
                          Sort-Object Name)
        }
        $queuedCount = $requests.Count
        Write-Log ('mailbox: {0} queued, running at most {1}' -f $requests.Count, $MaxJobs)
        # Read-JsonFile returns PSObjects, and PowerShell 5.1 refuses to index
        # those ("Cannot index into an object of type PSObject").  Anything read
        # back from disk is copied into a real dictionary first.
        $ledgerRaw = Read-JsonFile -Path $script:LedgerPath
        $ledger = [ordered]@{}
        if ($null -ne $ledgerRaw) {
            foreach ($prop in $ledgerRaw.PSObject.Properties) { $ledger[$prop.Name] = $prop.Value }
        }
        # Attempts per job: a job that cannot be completed must still produce
        # an answer, otherwise the caller waits forever and the desk re-runs it
        # on every single poll.
        $attemptsPath = Join-Path $script:StateDir 'mailbox-attempts.json'
        $attempts = [ordered]@{}
        $storedAttempts = Read-JsonFile -Path $attemptsPath
        if ($null -ne $storedAttempts) {
            foreach ($prop in $storedAttempts.PSObject.Properties) {
                $attempts[$prop.Name] = [int]$prop.Value
            }
        }
        $script:MaxAttempts = [int](Get-Property $script:Config 'mailbox_max_attempts' 3)

        if ($targetMode) {
            $targetAnswer = Invoke-TargetRecoveryJob -TargetBranch $TargetBranch -TargetJob $TargetJob -OutboxDir $outboxDir -Ledger $ledger
            if ($null -ne $targetAnswer) { $jobs += $targetAnswer }
        }
        foreach ($requestFile in ($requests | Select-Object -First $MaxJobs)) {
            $jobId = [System.IO.Path]::GetFileNameWithoutExtension($requestFile.Name)
            $answerPath = Join-Path $outboxDir ($jobId + '.json')
            if (Test-Path -LiteralPath $answerPath) {
                # The answer was written but a later step failed before it was
                # published.  Publish it now instead of dropping the request:
                # silently discarding a finished job left the caller waiting for
                # 15 minutes on 2026-10-29.
                Write-Log ('job {0} already has an answer on disk, publishing it instead of re-running' -f $jobId) 'WARN'
                Remove-Item -LiteralPath $requestFile.FullName -Force -ErrorAction SilentlyContinue
                $existing = Read-JsonFile -Path $answerPath
                if ($null -ne $existing) {
                    $normalised = [ordered]@{
                        id          = [string](Get-Property $existing 'id' $jobId)
                        kind        = [string](Get-Property $existing 'kind' 'unknown')
                        status      = [string](Get-Property $existing 'status' 'error')
                        summary     = [string](Get-Property $existing 'summary' '')
                        finished_at = [string](Get-Property $existing 'finished_at' '')
                    }
                    $jobs += $normalised
                    $ledger[$jobId] = $normalised
                }
                continue
            }
            $request = $null
            try {
                $request = Read-JsonFile -Path $requestFile.FullName
            } catch {
                Write-Log ('job {0} has broken JSON: {1}' -f $jobId, $_.Exception.Message) 'WARN'
            }
            if (-not $attempts.Contains($jobId)) { $attempts[$jobId] = 0 }
            $attempts[$jobId] = [int]$attempts[$jobId] + 1
            if ($attempts[$jobId] -gt $script:MaxAttempts) {
                # Give up loudly instead of looping forever.
                Write-Log ('job {0} exceeded {1} attempts, answering with an error' -f $jobId, $script:MaxAttempts) 'WARN'
                $failed = [ordered]@{
                    schema      = 'cgmd.mailbox.result.v1'
                    id          = $jobId
                    kind        = [string](Get-Property $request 'kind' 'unknown')
                    status      = 'error'
                    summary     = ('the desk tried {0} times and could not finish this job' -f $script:MaxAttempts)
                    detail      = [ordered]@{ attempts = $attempts[$jobId]; hint = 'see results/status/hub_mailbox.json log_tail' }
                    logs_tail   = @(Get-Tail -Path (Join-Path $script:LogDir ('mailbox-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))) -Count 30)
                    note        = [string](Get-Property $request 'note' '')
                    worker      = $env:COMPUTERNAME
                    finished_at = Get-BeijingStamp
                }
                Write-JsonFile -Path $answerPath -Data $failed
                Remove-Item -LiteralPath $requestFile.FullName -Force -ErrorAction SilentlyContinue
                $jobs += $failed
                continue
            }
            $started = Get-Date
            $outcome = $null
            try {
                if ($null -eq $request) {
                    $outcome = [ordered]@{ status = 'error'; summary = 'request JSON could not be parsed' }
                } else {
                    $outcome = Invoke-Job -Request $request
                }
            } catch {
                $outcome = [ordered]@{ status = 'error'; summary = ('job crashed: ' + $_.Exception.Message) }
            }
            $finished = Get-Date
            $result = [ordered]@{
                schema      = 'cgmd.mailbox.result.v1'
                id          = $jobId
                kind        = [string](Get-Property $request 'kind' 'unknown')
                status      = [string](Get-Property $outcome 'status' 'error')
                summary     = [string](Get-Property $outcome 'summary' '')
                detail      = Get-Property $outcome 'detail' $null
                logs_tail   = @(Get-Property $outcome 'logs_tail' @())
                note        = [string](Get-Property $request 'note' '')
                requested_by = [string](Get-Property $request 'from' 'unknown')
                started_at  = $started.ToUniversalTime().AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
                finished_at = $finished.ToUniversalTime().AddHours(8).ToString('yyyy-MM-ddTHH:mm:ss') + '+08:00'
                seconds     = [math]::Round(($finished - $started).TotalSeconds, 2)
                worker      = $env:COMPUTERNAME
            }
            Write-JsonFile -Path $answerPath -Data $result
            Remove-Item -LiteralPath $requestFile.FullName -Force -ErrorAction SilentlyContinue
            $ledger[$jobId] = [ordered]@{ kind = $result['kind']; status = $result['status'];
                                          finished_at = $result['finished_at']; summary = $result['summary'] }
            Write-Log ('job {0} ({1}) -> {2}: {3}' -f $jobId, $result['kind'], $result['status'], $result['summary'])
            $jobs += $result
        }

        # Peers: other projects cannot push into this repo (their session token
        # only covers their own repository), so the desk pulls their mailbox and
        # answers here.  Anonymous read is enough - every peer repo is public.
        try {
            $peerBudget = [int](Get-Property $script:Config 'peer_jobs_per_poll' 1)
            if (-not $targetMode -and $peerBudget -gt 0) {
                $peerAnswers = @(Invoke-PeerCycle -Budget $peerBudget -Ledger $ledger)
                if ($peerAnswers.Count -gt 0) { $jobs += $peerAnswers }
            }
        } catch {
            Write-Log ('peer cycle failed: ' + $_.Exception.Message) 'WARN'
        }

        if ($jobs.Count -gt 0) {
            $null = Publish-MailboxChanges -Message ('mailbox: {0} answer(s) from {1}' -f $jobs.Count, $env:COMPUTERNAME)
        }
        try { Write-JsonFile -Path $script:AttemptsPath -Data $attempts } catch {
            Write-Log ('attempt ledger write failed: ' + $_.Exception.Message) 'WARN'
        }
        try { Write-JsonFile -Path $script:LedgerPath -Data $ledger } catch {
            Write-Log ('ledger write failed: ' + $_.Exception.Message) 'WARN'
        }
        # Remember the last few answers: an idle cycle must not make the
        # published report look like nothing ever ran.
        if ($jobs.Count -gt 0) {
            $recentPath = Join-Path $script:StateDir 'mailbox-recent.json'
            $recent = @(Get-Property (Read-JsonFile -Path $recentPath) 'items' @())
            $fresh = @($jobs | ForEach-Object {
                [ordered]@{ id = $_['id']; kind = $_['kind']; status = $_['status'];
                            summary = $_['summary']; finished_at = $_['finished_at'] }
            })
            $merged = @($fresh) + @($recent)
            $newest = @($merged | Select-Object -First 20)
            Write-JsonFile -Path $recentPath -Data ([ordered]@{ items = $newest })
        }
    }
} catch {
    $mailboxState = 'error'
    if ($targetInvalid) { $mailboxState = 'invalid-target' }
    Write-Log ('mailbox cycle failed: ' + $_.Exception.Message) 'ERROR'
    Write-Log ($_.ScriptStackTrace) 'ERROR'
    # A crash after the work is done must not strand the answer on this disk.
    try {
        if (Test-Path -LiteralPath (Join-Path $script:Worktree '.git')) {
            $dirty = Invoke-Git -Directory $script:Worktree -GitArgs @('status', '--porcelain')
            if ($dirty.Output) {
                Write-Log 'publishing the mailbox state reached before the failure'
                $null = Publish-MailboxChanges -Message ('mailbox: partial publish after an error on {0}' -f $env:COMPUTERNAME)
            }
        }
    } catch { }
}

# Always leave a ledger behind, even when there was nothing to do: a remote
# reader has to be able to tell "worker ran, queue empty" from "worker never
# ran", and "the mailbox branch does not exist yet" from "machine is broken".
try {
    Write-JsonFile -Path $script:LastPath -Data ([ordered]@{
        schema       = 'cgmd.mailbox.worker.v1'
        generated_at = Get-BeijingStamp
        host         = $env:COMPUTERNAME
        ref          = $Ref
        state        = $mailboxState
        branch_created = $branchCreated
        init_note    = $script:InitNote
        worktree     = $script:Worktree
        queued       = $queuedCount
        max_jobs     = $MaxJobs
        allow_shell  = [bool]$AllowShell
        inbox        = @($requests | ForEach-Object { $_.Name })
        attempts     = $attempts
        log_tail     = @(Get-Tail -Path (Join-Path $script:LogDir ('mailbox-{0}.log' -f (Get-Date -Format 'yyyyMMdd'))) -Count 60)
        call_tail    = @(Get-Tail -Path (Join-Path $script:StateDir 'mailbox-call.log') -Count 40)
        peer_repos   = @(Get-Property $script:Config 'peer_repos' @())
        peers        = @($script:PeerInfo)
        target_branch = $TargetBranch
        target_job   = $TargetJob
        target_receipt = $script:TargetReceipt
        processed    = @($jobs | ForEach-Object { [ordered]@{ id = $_['id']; kind = $_['kind']; status = $_['status']; summary = $_['summary'] } })
        recent       = @(Get-Property (Read-JsonFile -Path (Join-Path $script:StateDir 'mailbox-recent.json')) 'items' @())
    })
} catch { }

if (-not $Quiet) {
    Write-Output (([ordered]@{
        schema    = 'cgmd.mailbox.worker.v1'
        ref       = $Ref
        processed = @($jobs | ForEach-Object { [ordered]@{ id = $_['id']; kind = $_['kind']; status = $_['status']; summary = $_['summary'] } })
    } | ConvertTo-Json -Depth 6))
}
if ($null -ne $script:MailboxLock) { try { $script:MailboxLock.Dispose() } catch { } }
if ($targetInvalid) { exit 2 }
if ($targetMode -and $mailboxState -ne 'ran') { exit 8 }
exit 0
