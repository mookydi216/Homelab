# Removes the Homelab PC helper: the scheduled task, its files, the "Homelab" firewall rules and the AI containers.
# Ollama, Sunshine and Docker Desktop stay installed (remove them in Settings > Apps if you want).
$ErrorActionPreference = 'Continue'
$Program = Join-Path $env:ProgramFiles 'HomelabPCHelper'
$Data = Join-Path $env:ProgramData 'HomelabPCHelper'
Stop-ScheduledTask -TaskName 'Homelab PC helper' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'Homelab PC helper' -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -like '*HomelabPCHelper\helper.ps1*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Get-NetFirewallRule -Group 'Homelab' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
$ai = Join-Path $Data 'ai'
if ((Get-Command docker -ErrorAction SilentlyContinue) -and (Test-Path (Join-Path $ai 'docker-compose.yml'))) {
    Push-Location $ai; & docker compose down; Pop-Location
}
[Environment]::SetEnvironmentVariable('OLLAMA_HOST', $null, 'Machine')
Remove-Item -Recurse -Force $Program, $Data -ErrorAction SilentlyContinue
Write-Host 'Homelab PC helper removed. In the Homelab app: Server > Gaming PC > Forget.' -ForegroundColor Green
