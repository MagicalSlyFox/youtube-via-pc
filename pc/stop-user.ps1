# Stop only proxy/dashboard processes started by the current user from this folder.
# SYSTEM scheduled tasks and processes of other users are left untouched. ASCII only.
$ErrorActionPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$targets = @('yt_sni_proxy.py', 'yt_dashboard.py')
$me = [string]$env:USERNAME
$killed = @()
$skipped = @()

foreach ($p in @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)) {
    $name = [string]$p.Name
    if ($name -notmatch '^pythonw?\.exe$') { continue }
    $cmd = [string]$p.CommandLine
    if (-not $cmd) { continue }
    $ours = $false
    foreach ($t in $targets) {
        $full = Join-Path $root $t
        if ($cmd.IndexOf($full, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { $ours = $true }
    }
    if (-not $ours) { continue }
    $owner = $null
    try {
        $o = Invoke-CimMethod -InputObject $p -MethodName GetOwner -ErrorAction Stop
        if ($o -and $o.ReturnValue -eq 0) { $owner = [string]$o.User }
    } catch { }
    if (-not $owner -or ($owner -ine $me)) {
        $skipped += [int]$p.ProcessId
        continue
    }
    try {
        Stop-Process -Id ([int]$p.ProcessId) -Force -ErrorAction Stop
        $killed += [int]$p.ProcessId
    } catch { $skipped += [int]$p.ProcessId }
}

if ($killed.Count -gt 0) { Write-Host ('Stopped user-mode processes: ' + ($killed -join ', ')) }
else { Write-Host 'No user-mode youtube-via-pc processes of this user were found.' }
if ($skipped.Count -gt 0) { Write-Host ('Left running (other user / SYSTEM or access denied): ' + ($skipped -join ', ')) }
exit 0
