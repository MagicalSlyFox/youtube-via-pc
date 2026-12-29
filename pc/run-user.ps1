# Start the YouTube-via-PC proxy and dashboard for the current user.
# No administrator rights are required. If a SYSTEM instance is already
# listening, this script only opens the existing panel in the browser.
# ASCII only.
param(
    [switch]$NoBrowser
)
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = $PSScriptRoot

function Fail([string]$message) {
    Write-Host ('ERROR: ' + $message)
    exit 1
}
function Test-Listen([int]$port) {
    $l = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    return [bool]$l
}
function Resolve-Pythonw($cfg) {
    $cands = @()
    if ($cfg.pythonw_path) { $cands += [string]$cfg.pythonw_path }
    if ($cfg.python_path) {
        $p = Split-Path -Parent ([string]$cfg.python_path)
        if ($p) { $cands += (Join-Path $p 'pythonw.exe') }
    }
    foreach ($c in $cands) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    foreach ($n in @('pythonw.exe', 'python.exe')) {
        $cmd = Get-Command $n -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { return $cmd.Source }
    }
    return $null
}
function Show-LogTail([string]$path) {
    if (Test-Path -LiteralPath $path) {
        Get-Content -LiteralPath $path -Tail 5 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ('  ' + $_) }
    }
}

$cfgPath = Join-Path $root 'config.json'
if ($env:YT_CONFIG) { $cfgPath = $env:YT_CONFIG }
if (-not (Test-Path -LiteralPath $cfgPath)) {
    Fail ('config not found: ' + $cfgPath + '. Copy config.example.json to config.json and fill it in.')
}
try {
    $cfg = Get-Content -Raw -Encoding UTF8 -LiteralPath $cfgPath | ConvertFrom-Json
} catch {
    Fail ('cannot parse ' + $cfgPath + ': ' + $_.Exception.Message)
}

$proxyPort = if ($cfg.proxy_port) { [int]$cfg.proxy_port } else { 8443 }
$dashboardPort = if ($cfg.dashboard_port) { [int]$cfg.dashboard_port } else { 8090 }
$proxyScript = Join-Path $root 'yt_sni_proxy.py'
$dashboardScript = Join-Path $root 'yt_dashboard.py'
foreach ($s in @($proxyScript, $dashboardScript)) {
    if (-not (Test-Path -LiteralPath $s)) { Fail ('missing ' + $s) }
}
$url = 'http://127.0.0.1:' + $dashboardPort + '/'

# An already running instance (for example the SYSTEM scheduled tasks)
# needs no second copy: just show its panel.
if ((Test-Listen $proxyPort) -and (Test-Listen $dashboardPort)) {
    Write-Host ('Already running: ' + $url)
    if (-not $NoBrowser) { Start-Process $url }
    exit 0
}

$pythonw = Resolve-Pythonw $cfg
if (-not $pythonw) {
    Fail 'pythonw.exe not found. Install Python 3 or set pythonw_path in config.json.'
}

if (-not (Test-Listen $proxyPort)) {
    Start-Process -FilePath $pythonw -ArgumentList @('"' + $proxyScript + '"') -WorkingDirectory $root -WindowStyle Hidden
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 250
        if (Test-Listen $proxyPort) { break }
    }
    if (-not (Test-Listen $proxyPort)) {
        Write-Host ('ERROR: proxy did not start on port ' + $proxyPort + '.')
        Show-LogTail (Join-Path $root 'yt_sni_proxy.log')
        exit 1
    }
    Write-Host ('Proxy started on port ' + $proxyPort)
}

if (-not (Test-Listen $dashboardPort)) {
    Start-Process -FilePath $pythonw -ArgumentList @('"' + $dashboardScript + '"', '--user-mode') -WorkingDirectory $root -WindowStyle Hidden
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 250
        if (Test-Listen $dashboardPort) { break }
    }
    if (-not (Test-Listen $dashboardPort)) {
        Write-Host ('ERROR: dashboard did not start on port ' + $dashboardPort + '.')
        Show-LogTail (Join-Path $root 'yt_dashboard.log')
        exit 1
    }
    Write-Host ('Dashboard started: ' + $url)
}

if (-not $NoBrowser) { Start-Process $url }
Write-Host 'Ready. To stop user-mode processes run stop-user.ps1.'
exit 0
