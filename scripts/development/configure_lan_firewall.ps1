[CmdletBinding()]
param(
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
# Only the ESP32 TLS gateway is reachable from the network. The backend (8000) and the app (5173) listen on 127.0.0.1 and must not be opened: the gateway forwards only the
# device routes to the loopback backend, and the device authenticates with its own key. The gateway rule keeps the Public profile because a phone hotspot is classified Public.
$rules = @(
    @{ Name = 'TORQVA LAN ESP32 TLS Gateway'; Port = 8443; Program = 'C:\Program Files\Python313\python.exe' }
)
# Rules written by earlier versions of this script opened the app and the API to the subnet; they are removed whenever the script runs.
foreach ($old in 'TORQVA LAN Frontend', 'TORQVA LAN Backend API') {
    Get-NetFirewallRule -DisplayName $old -ErrorAction SilentlyContinue | Remove-NetFirewallRule
}

foreach ($rule in $rules) {
    Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (-not $Remove) {
        New-NetFirewallRule `
            -DisplayName $rule.Name `
            -Description "TORQVA trusted-LAN TCP $($rule.Port); no internet-wide remote addresses" `
            -Direction Inbound `
            -Action Allow `
            -Protocol TCP `
            -LocalPort $rule.Port `
            -Program $rule.Program `
            -RemoteAddress LocalSubnet `
            -Profile Private,Public | Out-Null
    }
}

if ($Remove) {
    Write-Host 'TORQVA LAN firewall rules removed.'
} else {
    Get-NetFirewallRule -DisplayName 'TORQVA LAN *' |
        Get-NetFirewallPortFilter |
        Select-Object InstanceID, Protocol, LocalPort |
        Format-Table -AutoSize
    Write-Host 'TORQVA LAN firewall rules installed for LocalSubnet only.'
}
