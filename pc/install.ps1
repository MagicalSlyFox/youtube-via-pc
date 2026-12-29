# Install the PC part of youtube-via-pc (Windows PowerShell 5+).
# Run from an elevated PowerShell. ASCII only.
param(
    [switch]$SkipDependencies
)
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot
$log = 'C:\Users\Public\yt-via-pc-install.log'
"=== $(Get-Date -Format o) ===" | Set-Content -Path $log -Encoding UTF8
function Log($m) { Add-Content -Path $log -Value ("[" + (Get-Date -Format 'HH:mm:ss') + "] " + $m) }

$cfgPath = Join-Path $root 'config.json'
if (-not (Test-Path -LiteralPath $cfgPath)) {
    Log "FATAL: $cfgPath not found. Copy config.example.json to config.json and fill it."
    exit 1
}
try { $cfg = Get-Content -Raw -Encoding UTF8 -LiteralPath $cfgPath | ConvertFrom-Json }
catch { Log ("FATAL: cannot parse config.json: " + $_.Exception.Message); exit 1 }

if (-not $cfg.router_password -or $cfg.router_password -eq 'CHANGE_ME') {
    Log 'FATAL: set router_password in config.json (copy config.example.json first).'
    exit 1
}

$proxyPort = if ($cfg.proxy_port) { [int]$cfg.proxy_port } else { 8443 }
$dashboardPort = if ($cfg.dashboard_port) { [int]$cfg.dashboard_port } else { 8090 }
$proxyTaskName = if ($cfg.task_proxy_name) { [string]$cfg.task_proxy_name } else { 'YoutubeViaPcProxy' }
$dashboardTaskName = if ($cfg.task_dashboard_name) { [string]$cfg.task_dashboard_name } else { 'YoutubeViaPcDashboard' }
$proxyAllowed = @($cfg.proxy_allowed_remote)
if ($proxyAllowed.Count -eq 0) { $proxyAllowed = @('10.77.31.0/24', '10.88.63.0/24', '10.77.31.1') }
$dashboardAllowed = @($cfg.dashboard_allowed_remote)
if ($dashboardAllowed.Count -eq 0) { $dashboardAllowed = @('10.77.31.0/24', '10.88.63.0/24') }

# Resolve python.exe / pythonw.exe.
$python = $null
$pythonw = $null
if ($cfg.python_path -and (Test-Path -LiteralPath ([string]$cfg.python_path))) { $python = [string]$cfg.python_path }
if ($cfg.pythonw_path -and (Test-Path -LiteralPath ([string]$cfg.pythonw_path))) { $pythonw = [string]$cfg.pythonw_path }
if (-not $pythonw -and $python) {
    $cand = Join-Path (Split-Path $python) 'pythonw.exe'
    if (Test-Path -LiteralPath $cand) { $pythonw = $cand }
}
if (-not $python -and $pythonw) {
    $cand = Join-Path (Split-Path $pythonw) 'python.exe'
    if (Test-Path -LiteralPath $cand) { $python = $cand }
}
if (-not $python) {
    $c = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($c) { $python = $c.Source }
}
if (-not $python -and -not $pythonw) {
    $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $found = & $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null
        if ($found -and (Test-Path -LiteralPath $found.Trim())) { $python = $found.Trim() }
    }
}
if (-not $pythonw -and $python) {
    $cand = Join-Path (Split-Path $python) 'pythonw.exe'
    if (Test-Path -LiteralPath $cand) { $pythonw = $cand }
}
if (-not $pythonw -or -not (Test-Path -LiteralPath $pythonw)) {
    Log 'FATAL: pythonw.exe not found. Set python_path/pythonw_path in config.json.'
    exit 1
}
Log ("python=" + $python)
Log ("pythonw=" + $pythonw)

if (-not $SkipDependencies) {
    $req = Join-Path $root 'requirements.txt'
    if ((Test-Path -LiteralPath $req) -and $python) {
        try {
            $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', '-r', $req)
            $pipOut = & $python @pipArgs 2>&1 | Out-String
            if ($LASTEXITCODE -eq 0) { Log 'python dependencies installed/up-to-date' }
            else {
                Log ('WARNING: pip install failed (exit ' + $LASTEXITCODE + ')')
                Log (($pipOut -split "`r?`n" | Select-Object -Last 4) -join ' | ')
                Log 'Dashboard will start, but 3011 polling needs pycryptodome and ecdsa.'
            }
        } catch { Log ('WARNING: pip install error: ' + $_.Exception.Message) }
    }
}

$proxyScript = Join-Path $root 'yt_sni_proxy.py'
$dashboardScript = Join-Path $root 'yt_dashboard.py'
foreach ($s in @($proxyScript, $dashboardScript)) {
    if (-not (Test-Path -LiteralPath $s)) { Log ("FATAL: missing " + $s); exit 1 }
}

# Stop old tasks and any Python listeners on configured ports.
foreach ($name in @($proxyTaskName, $dashboardTaskName)) {
    try { Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue } catch {}
}
Start-Sleep -Milliseconds 900
foreach ($port in @($proxyPort, $dashboardPort)) {
    foreach ($x in @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
        $proc = Get-Process -Id $x.OwningProcess -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match '^pythonw?$') {
            Stop-Process -Id $x.OwningProcess -Force -ErrorAction SilentlyContinue
            Log ("stopped python listener on port $port pid=" + $x.OwningProcess)
        }
    }
}
Start-Sleep -Milliseconds 500

# Firewall rules.
try {
    Remove-NetFirewallRule -DisplayName 'ytpc-proxy-in' -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName 'ytpc-proxy-in' -Direction Inbound -Protocol TCP -LocalPort $proxyPort -RemoteAddress $proxyAllowed -Action Allow -Profile Any -Enabled True | Out-Null
    Log ("firewall ytpc-proxy-in: TCP $proxyPort from " + ($proxyAllowed -join ', '))
} catch { Log ('firewall proxy ERR: ' + $_.Exception.Message) }
try {
    Remove-NetFirewallRule -DisplayName 'ytpc-dashboard-in' -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName 'ytpc-dashboard-in' -Direction Inbound -Protocol TCP -LocalPort $dashboardPort -RemoteAddress $dashboardAllowed -Action Allow -Profile Any -Enabled True | Out-Null
    Log ("firewall ytpc-dashboard-in: TCP $dashboardPort from " + ($dashboardAllowed -join ', '))
} catch { Log ('firewall dashboard ERR: ' + $_.Exception.Message) }

# Scheduled tasks (SYSTEM, at startup).
function Register-YtTask([string]$name, [string]$scriptPath) {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument ('"' + $scriptPath + '"') -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Days 0)
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Log ("registered task: " + $name)
}
try {
    Register-YtTask $proxyTaskName $proxyScript
    Register-YtTask $dashboardTaskName $dashboardScript
    Start-ScheduledTask -TaskName $proxyTaskName
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName $dashboardTaskName
    Start-Sleep -Seconds 3
    Log 'tasks started'
} catch { Log ('task install ERR: ' + $_.Exception.Message) }

# Report status.
Log '--- status ---'
$okProxy = $false
$okDash = $false
try {
    $l = Get-NetTCPConnection -LocalPort $proxyPort -State Listen -ErrorAction Stop | Select-Object -First 1
    Log ("proxy listener pid=" + $l.OwningProcess)
    $okProxy = $true
} catch { Log ("proxy listener ERR: " + $_.Exception.Message) }
try {
    $l = Get-NetTCPConnection -LocalPort $dashboardPort -State Listen -ErrorAction Stop | Select-Object -First 1
    Log ("dashboard listener pid=" + $l.OwningProcess)
    $okDash = $true
} catch { Log ("dashboard listener ERR: " + $_.Exception.Message) }
foreach ($name in @($proxyTaskName, $dashboardTaskName)) {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($t) { Log ("task " + $name + ": " + $t.State) } else { Log ("task not found: " + $name) }
}
Log ("dashboard: http://<PC-LAN-IP>:" + $dashboardPort + "/")
if ($okProxy -and $okDash) { Log 'INSTALL OK'; exit 0 } else { Log 'INSTALL INCOMPLETE'; exit 1 }
