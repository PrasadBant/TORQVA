[CmdletBinding()]
param(
    # Optional: without it the launcher uses the Wi-Fi adapter chosen once with `python -m torqva.device.lan_address set "<adapter name>"` (its current address),
    # then the default route. An address given here overrides both for this run.
    [ValidatePattern('^(?:\d{1,3}\.){3}\d{1,3}$')]
    [string]$LanHost = '',
    [switch]$AutoConnectUsb
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$frontend = Join-Path $repo 'frontend'
if ($LanHost) { $env:TORQVA_LAN_HOST = $LanHost }
$env:TORQVA_AUTOCONNECT = if ($AutoConnectUsb) { '1' } else { '0' }

Write-Host ("Starting TORQVA LAN mode" + $(if ($LanHost) { " for $LanHost" } else { ' (address from the selected Wi-Fi adapter)' }))
Write-Host 'USB autoconnect:' ($(if ($AutoConnectUsb) { 'enabled' } else { 'disabled; connect deliberately in Hardware Manager' }))
& 'C:\Program Files\nodejs\npm.cmd' run dev:lan --prefix $frontend
exit $LASTEXITCODE
