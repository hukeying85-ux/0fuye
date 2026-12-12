[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$OutputPath,
    [string]$StatusPath = '',
    [switch]$CaptureOnly
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$OutputPath = [System.IO.Path]::GetFullPath($OutputPath)
$parent = Split-Path -Parent $OutputPath
if (-not (Test-Path -LiteralPath $parent)) {
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
}
if (-not $StatusPath) {
    $StatusPath = $OutputPath + '.capture.json'
}
$StatusPath = [System.IO.Path]::GetFullPath($StatusPath)

function Write-CaptureStatus {
    param([object]$Value)
    try {
        $json = $Value | ConvertTo-Json -Depth 5
        [System.IO.File]::WriteAllText(
            $StatusPath, $json,
            (New-Object System.Text.UTF8Encoding($false))
        )
    } catch { }
}

function Capture-InteractiveScreen {
    # This is called only in the interactive-token task below. The mailbox poll
    # itself can run without a usable window station, where CopyFromScreen throws
    # Win32 error 6 (invalid handle).
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing

    # Open the local ComfyUI UI while the first Krea2 sampler is active, so the
    # photo documents a real run state rather than a synthetic status card.
    Start-Process -FilePath 'http://127.0.0.1:8197/' | Out-Null
    # The first ComfyUI frontend load can take longer than the sampler startup.
    # Wait for it to leave its loading splash so the physical capture can show
    # the active UI/queue state, not just a browser navigation in progress.
    Start-Sleep -Seconds 20

    $screen = [System.Windows.Forms.Screen]::PrimaryScreen
    if ($null -eq $screen) {
        throw 'The interactive session has no primary screen.'
    }
    $bounds = $screen.Bounds
    if ($bounds.Width -lt 320 -or $bounds.Height -lt 240) {
        throw ('Invalid primary-screen bounds: {0}x{1}' -f $bounds.Width, $bounds.Height)
    }

    $bitmap = New-Object System.Drawing.Bitmap -ArgumentList $bounds.Width, $bounds.Height
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
        $bitmap.Save($OutputPath, [System.Drawing.Imaging.ImageFormat]::Png)
    } finally {
        $graphics.Dispose()
        $bitmap.Dispose()
    }

    $file = Get-Item -LiteralPath $OutputPath -ErrorAction Stop
    if ($file.Length -lt 4096) {
        throw ('Captured PNG is unexpectedly small: {0} bytes' -f $file.Length)
    }
    return [ordered]@{
        ok = $true
        path = $file.FullName
        bytes = [long]$file.Length
        session_id = [Diagnostics.Process]::GetCurrentProcess().SessionId
        screen = [ordered]@{ x = $bounds.X; y = $bounds.Y; width = $bounds.Width; height = $bounds.Height }
    }
}

if ($CaptureOnly) {
    try {
        $status = Capture-InteractiveScreen
        Write-CaptureStatus -Value $status
        $status | ConvertTo-Json -Compress -Depth 5
        exit 0
    } catch {
        $status = [ordered]@{
            ok = $false
            error = $_.Exception.Message
            session_id = [Diagnostics.Process]::GetCurrentProcess().SessionId
        }
        Write-CaptureStatus -Value $status
        Write-Error $_
        exit 1
    }
}

# Run the screen read inside the logged-in user's interactive session. The
# scheduled mailbox worker may have a noninteractive window station even when
# its account is the desktop user; a direct CopyFromScreen then fails with an
# invalid handle. Interactive logon uses the existing user token and requires
# no password or credential material.
$taskName = 'CGMD-Krea2-ScreenCapture-' + [Guid]::NewGuid().ToString('N')
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$scriptArg = '"' + $PSCommandPath + '"'
$outputArg = '"' + $OutputPath + '"'
$statusArg = '"' + $StatusPath + '"'
$arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ' + $scriptArg +
    ' -OutputPath ' + $outputArg + ' -StatusPath ' + $statusArg + ' -CaptureOnly'
$action = New-ScheduledTaskAction -Execute $ps -Argument $arguments -WorkingDirectory $parent
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
$captured = $false
try {
    Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
    $deadline = (Get-Date).AddSeconds(55)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $StatusPath -PathType Leaf) {
            $status = Get-Content -LiteralPath $StatusPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($status.ok -ne $true) {
                throw ('Interactive capture task reported failure: ' + [string]$status.error)
            }
            if ((Test-Path -LiteralPath $OutputPath -PathType Leaf) -and
                (Get-Item -LiteralPath $OutputPath).Length -ge 4096) {
                $captured = $true
                break
            }
        }
        Start-Sleep -Seconds 1
    }
    if (-not $captured) {
        $state = 'unknown'
        $lastResult = 'unknown'
        try {
            $task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
            $state = [string]$task.State
            $info = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction Stop
            $lastResult = [string]$info.LastTaskResult
        } catch { }
        $statusText = ''
        if (Test-Path -LiteralPath $StatusPath -PathType Leaf) {
            $statusText = Get-Content -LiteralPath $StatusPath -Raw -Encoding UTF8
        }
        throw ('Interactive capture produced no PNG (task state {0}, result {1}; {2})' -f
            $state, $lastResult, $statusText)
    }
    Get-Item -LiteralPath $OutputPath | Select-Object FullName, Length
} finally {
    try {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    } catch { }
    try {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    } catch { }
}
