# Start Stemroom on every interface so the MacBook and phones on the LAN can reach it.
# Copy this file to D:\stemroom\start.ps1 or run it from app\scripts\windows; both work.
#   $env:STEMROOM_PORT = 8765    port (default 8765)
$here = $PSScriptRoot
if (Test-Path (Join-Path $here 'app\scripts\windows\env.ps1')) { $here = Join-Path $here 'app\scripts\windows' }
. (Join-Path $here 'env.ps1')

Set-Location $App
$port = if ($env:STEMROOM_PORT) { $env:STEMROOM_PORT } else { '8765' }
& (Join-Path $App '.venv\Scripts\uvicorn.exe') server.app:app --host 0.0.0.0 --port $port @args
