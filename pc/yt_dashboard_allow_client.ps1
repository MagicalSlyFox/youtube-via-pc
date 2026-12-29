# Make sure the Windows Firewall allow rules of the project include a client subnet.
# Run by the dashboard after applying a range on MikroTik. Needs admin/SYSTEM rights only
# when a rule actually has to be changed. ASCII only. Prints one JSON object.
param(
    [Parameter(Mandatory = $true)][string]$Subnet
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$changed = @()
$missing = @()

# Windows may store an address as 10.0.0.0/24, 10.0.0.0/255.255.255.0 or a
# bare IP. Normalize to CIDR so an already allowed subnet is recognized.
function ConvertTo-CanonicalCidr([string]$entry) {
    $entry = $entry.Trim()
    if ($entry -match '^(\d{1,3}\.){3}\d{1,3}$') { return ($entry + '/32') }
    if ($entry -match '^((?:\d{1,3}\.){3}\d{1,3})/((?:\d{1,3}\.){3}\d{1,3})$') {
        $ip = $Matches[1]
        $bits = ''
        foreach ($octet in $Matches[2].Split('.')) {
            $bits += ([Convert]::ToString([int]$octet, 2)).PadLeft(8, '0')
        }
        return ($ip + '/' + $bits.TrimEnd('0').Length)
    }
    if ($entry -match '^((?:\d{1,3}\.){3}\d{1,3})/(\d{1,2})$') {
        return ($Matches[1] + '/' + $Matches[2])
    }
    return $null
}

try {
    foreach ($name in @('ytpc-proxy-in', 'ytpc-dashboard-in')) {
        $rule = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $rule) { $missing += $name; continue }
        $af = $rule | Get-NetFirewallAddressFilter -ErrorAction Stop
        $cur = @($af.RemoteAddress)
        if ($cur -contains 'Any') { continue }
        $covered = $false
        foreach ($item in $cur) {
            $canon = ConvertTo-CanonicalCidr ([string]$item)
            if ($canon -and ($canon -ieq $Subnet)) { $covered = $true; break }
        }
        if ($covered) { continue }
        $new = @($cur + $Subnet | Select-Object -Unique)
        Set-NetFirewallRule -DisplayName $name -RemoteAddress $new -ErrorAction Stop
        $changed += $name
    }
    [ordered]@{ success = $true; changed = $changed; missing = $missing; error = $null } | ConvertTo-Json -Compress
} catch {
    [ordered]@{ success = $false; changed = $changed; missing = $missing; error = $_.Exception.Message } | ConvertTo-Json -Compress
}
