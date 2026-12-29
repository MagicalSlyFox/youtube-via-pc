# Snapshot of the PC side for the YouTube dashboard (ASCII only).
param(
    [int]$ProxyPort = 8443,
    [string]$ProxyTaskName = 'YoutubeViaPcProxy'
)
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$res = [ordered]@{}

$listener = Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listener) {
    $proc = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
    $started = $null
    if ($proc -and $proc.StartTime) { $started = $proc.StartTime.ToString('o') }
    $res.proxy = [ordered]@{
        pid = [int]$listener.OwningProcess
        address = [string]$listener.LocalAddress
        port = $ProxyPort
        process = if ($proc) { [string]$proc.ProcessName } else { $null }
        started_at = $started
    }
} else {
    $res.proxy = $null
}

$task = Get-ScheduledTask -TaskName $ProxyTaskName -ErrorAction SilentlyContinue | Select-Object -First 1
if ($task) {
    $ti = Get-ScheduledTaskInfo -TaskName $ProxyTaskName -ErrorAction SilentlyContinue
    $lastRun = $null
    if ($ti -and $ti.LastRunTime -and $ti.LastRunTime.Year -gt 2000) { $lastRun = $ti.LastRunTime.ToString('o') }
    $res.task = [ordered]@{
        name = [string]$task.TaskName
        state = [string]$task.State
        last_result = if ($ti) { [int]$ti.LastTaskResult } else { $null }
        last_run = $lastRun
    }
} else {
    $res.task = $null
}

$zap = @()
foreach ($p in @(Get-Process winws2 -ErrorAction SilentlyContinue)) {
    $st = $null
    if ($p.StartTime) { $st = $p.StartTime.ToString('o') }
    $zap += [ordered]@{ pid = [int]$p.Id; started_at = $st }
}
$res.zapret = $zap

$clients = 0
$upstreams = @()
$upstreamList = @()
if ($listener) {
    $conns = @(Get-NetTCPConnection -OwningProcess $listener.OwningProcess -State Established -ErrorAction SilentlyContinue)
    $clients = @($conns | Where-Object { $_.LocalPort -eq $ProxyPort }).Count
    $up = @($conns | Where-Object { $_.LocalPort -ne $ProxyPort -and $_.RemoteAddress -ne '127.0.0.1' -and $_.RemoteAddress -ne '::1' })
    $upstreamList = $up
    $upstreams = @($up | Group-Object RemoteAddress | Sort-Object Count -Descending | Select-Object -First 12 | ForEach-Object {
        [ordered]@{ ip = [string]$_.Name; count = [int]$_.Count }
    })
}
$res.clients = [int]$clients
$res.upstream_total = [int]$upstreamList.Count
$res.upstreams = $upstreams
$res.host = [string]$env:COMPUTERNAME
$res | ConvertTo-Json -Depth 6 -Compress
