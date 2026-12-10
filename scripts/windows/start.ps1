# Start Stemroom on every interface so the MacBook and phones on the LAN can reach it.
# Once, as administrator, open the port for Private networks (and set the network profile to Private):
#   New-NetFirewallRule -DisplayName "Stemroom" -Direction Inbound -Protocol TCP -LocalPort 8765 -Action Allow -Profile Private
# First run: open http://localhost:8765 on this PC to create the host account.
# Copy this file to the base folder (e.g. D:\snubbyoke\start.ps1, beside the stemroom\ checkout) or run it
# from stemroom\scripts\windows; both work.
#   $env:STEMROOM_PORT = 8765    port (default 8765)
$here = $PSScriptRoot
if (Test-Path (Join-Path $here 'stemroom\scripts\windows\env.ps1')) { $here = Join-Path $here 'stemroom\scripts\windows' }
. (Join-Path $here 'env.ps1')

Set-Location $App
$port = if ($env:STEMROOM_PORT) { $env:STEMROOM_PORT } else { '8765' }
& (Join-Path $App '.venv\Scripts\uvicorn.exe') server.app:app --host 0.0.0.0 --port $port @args
