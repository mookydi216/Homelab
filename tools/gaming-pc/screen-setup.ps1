# One-time setup for the gaming PC screen source (2026-11-26).
# Run this in an ADMIN PowerShell on the gaming PC (the one with tools/gaming-pc/helper.ps1).
# It installs/starts TightVNC and opens port 5900 ONLY to the Homelab server. The VNC password is set
# in TightVNC's tray UI on first run; then add the same password to the agent's config.toml:
#   [screen]
#   gaming_vnc_host = "192.168.1.60"
#   gaming_vnc_port = 5900
#   gaming_vnc_password = "the-password-you-set"
# Restart the agent. The phone/WebUI Screens page then shows a "Gaming PC" chip. Moonlight remains the
# fast path for games: this VNC source is for ordinary desktop view/control.

param(
  [Parameter(Mandatory=$true)][string]$ServerIp,
  [int]$Port = 5900
)

$ErrorActionPreference = 'Stop'
$svc = Get-Service -Name 'tvnserver' -ErrorAction SilentlyContinue
if (-not $svc) {
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    winget install --id TightVNC.TightVNC -e --accept-source-agreements --accept-package-agreements
  } elseif (Get-Command choco -ErrorAction SilentlyContinue) {
    choco install tightvnc -y
  } else {
    throw "TightVNC is not installed and neither winget nor choco is available. Install TightVNC manually, then rerun this script."
  }
  $svc = Get-Service -Name 'tvnserver' -ErrorAction SilentlyContinue
}
if (-not $svc) { throw "TightVNC service 'tvnserver' was not found after installation." }

# Only the Homelab server may reach the VNC port. Everything else on the LAN stays blocked.
$ruleName = 'Homelab Gaming PC screen (VNC)'
Remove-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port `
  -RemoteAddress $ServerIp -Action Allow -Profile Private,Domain | Out-Null

Set-Service -Name 'tvnserver' -StartupType Automatic
Start-Service -Name 'tvnserver'
"OK: TightVNC is running on port $Port (only $ServerIp may connect). Set its password in the tray UI, then update the agent config and restart the agent."
