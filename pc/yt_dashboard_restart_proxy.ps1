# Restart the YouTube SNI proxy task and print a compact JSON result (ASCII only).
param(
    [int]$ProxyPort = 8443,
    [string]$ProxyTaskName = 'YoutubeViaPcProxy'
)
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Error.Clear()

$name = $ProxyTaskName
$old = $null
$l = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($l) { $old = [int]$l.OwningProcess }

Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 900
foreach ($x in @(Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue)) {
    Stop-Process -Id $x.OwningProcess -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 400
Start-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3

$new = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$newpid = $null
if ($new) { $newpid = [int]$new.OwningProcess }
$task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue | Select-Object -First 1
$state = $null
if ($task) { $state = [string]$task.State }
$err = $null
if (-not $new -and $Error.Count -gt 0) { $err = ($Error[0] | Out-String).Trim() }

[ordered]@{
    success = [bool]$new
    old_pid = $old
    new_pid = $newpid
    state = $state
    error = $err
} | ConvertTo-Json -Compress
