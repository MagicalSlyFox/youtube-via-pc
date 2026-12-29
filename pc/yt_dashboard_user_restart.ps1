# Restart the SNI proxy as the current user (no Task Scheduler, no UAC). ASCII only.
# Prints one JSON object with success / old_pid / new_pid / state / error.
param(
    [int]$ProxyPort = 8443,
    [string]$ProxyScript = '',
    [string]$Pythonw = '',
    [string]$WorkDir = ''
)
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Emit($obj) { $obj | ConvertTo-Json -Compress }

if (-not $ProxyScript -or -not (Test-Path -LiteralPath $ProxyScript)) {
    Emit ([ordered]@{ success = $false; old_pid = $null; new_pid = $null; state = $null; error = 'proxy script not found: ' + $ProxyScript })
    exit 0
}
if (-not $Pythonw -or -not (Test-Path -LiteralPath $Pythonw)) {
    Emit ([ordered]@{ success = $false; old_pid = $null; new_pid = $null; state = $null; error = 'pythonw.exe not found: ' + $Pythonw })
    exit 0
}
if (-not $WorkDir) { $WorkDir = Split-Path -Parent $ProxyScript }

$old = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$oldPid = $null
if ($old) {
    $oldPid = [int]$old.OwningProcess
    $proc = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $oldPid) -ErrorAction SilentlyContinue
    $cmd = ''
    $name = ''
    if ($proc) {
        if ($proc.CommandLine) { $cmd = [string]$proc.CommandLine }
        if ($proc.Name) { $name = [string]$proc.Name }
    }
    $ours = ($cmd.IndexOf($ProxyScript, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) -and ($name -match '^pythonw?\.exe$')
    if (-not $ours) {
        Emit ([ordered]@{
            success = $false
            old_pid = $oldPid
            new_pid = $null
            state = $null
            error = ('Port ' + $ProxyPort + ' is used by PID ' + $oldPid + ', which is not the proxy of this folder. It may be a SYSTEM instance; restart it from its dashboard or with administrator rights.')
        })
        exit 0
    }
    Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 25; $i++) {
        $still = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $still) { break }
        Start-Sleep -Milliseconds 200
    }
    $still = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($still) {
        Emit ([ordered]@{
            success = $false
            old_pid = $oldPid
            new_pid = $null
            state = $null
            error = ('Cannot stop PID ' + $oldPid + ' on port ' + $ProxyPort + ' (probably started by another user or as SYSTEM).')
        })
        exit 0
    }
}

Start-Process -FilePath $Pythonw -ArgumentList @('"' + $ProxyScript + '"') -WorkingDirectory $WorkDir -WindowStyle Hidden
$newPid = $null
for ($i = 0; $i -lt 48; $i++) {
    Start-Sleep -Milliseconds 250
    $new = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($new) { $newPid = [int]$new.OwningProcess; break }
}
if ($newPid) {
    Emit ([ordered]@{ success = $true; old_pid = $oldPid; new_pid = $newPid; state = 'Running'; error = $null })
} else {
    Emit ([ordered]@{ success = $false; old_pid = $oldPid; new_pid = $null; state = $null; error = ('Proxy did not start listening on port ' + $ProxyPort + '. See yt_sni_proxy.log.') })
}
exit 0
