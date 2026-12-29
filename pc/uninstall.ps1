# Remove the PC tasks and firewall rules created by install.ps1 (ASCII only).
# Does not remove files and does not change MikroTik.
param(
    [switch]$KeepFirewall
)
$ErrorActionPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$log = 'C:\Users\Public\yt-via-pc-uninstall.log'
"=== $(Get-Date -Format o) ===" | Set-Content -Path $log -Encoding UTF8
function Log($m) { Add-Content -Path $log -Value ("[" + (Get-Date -Format 'HH:mm:ss') + "] " + $m) }

$proxyPort = 8443
$dashboardPort = 8090
$proxyTaskName = 'YoutubeViaPcProxy'
$dashboardTaskName = 'YoutubeViaPcDashboard'
$cfgPath = Join-Path $root 'config.json'
if (Test-Path -LiteralPath $cfgPath) {
    try {
        $cfg = Get-Content -Raw -Encoding UTF8 -LiteralPath $cfgPath | ConvertFrom-Json
        if ($cfg.proxy_port) { $proxyPort = [int]$cfg.proxy_port }
        if ($cfg.dashboard_port) { $dashboardPort = [int]$cfg.dashboard_port }
        if ($cfg.task_proxy_name) { $proxyTaskName = [string]$cfg.task_proxy_name }
        if ($cfg.task_dashboard_name) { $dashboardTaskName = [string]$cfg.task_dashboard_name }
    } catch { Log ('config parse warning: ' + $_.Exception.Message) }
}

foreach ($name in @($proxyTaskName, $dashboardTaskName)) {
    try {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        Log ("removed task: " + $name)
    } catch { Log ("task remove ERR ($name): " + $_.Exception.Message) }
}
Start-Sleep -Milliseconds 800
foreach ($port in @($proxyPort, $dashboardPort)) {
    foreach ($x in @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
        $proc = Get-Process -Id $x.OwningProcess -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match '^pythonw?$') {
            Stop-Process -Id $x.OwningProcess -Force -ErrorAction SilentlyContinue
            Log ("stopped python listener on port $port pid=" + $x.OwningProcess)
        }
    }
}
if (-not $KeepFirewall) {
    foreach ($rule in @('ytpc-proxy-in', 'ytpc-dashboard-in')) {
        Remove-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
        Log ("removed firewall rule (if existed): " + $rule)
    }
}
Log 'UNINSTALL DONE (files and MikroTik config were not touched)'
exit 0
