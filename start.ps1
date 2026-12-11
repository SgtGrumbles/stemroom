# Start Stemroom on every interface so the MacBook and phones on the LAN can reach it.
# Once, as administrator, open the port for Private networks (and set the network profile to Private):
#   New-NetFirewallRule -DisplayName "Stemroom" -Direction Inbound -Protocol TCP -LocalPort 8765 -Action Allow -Profile Private
# First run: open http://localhost:8765 on this PC to create the host account.
# Windows version of run.sh; scripts\windows\env.ps1 keeps data and caches off C:.
#   $env:STEMROOM_PORT = 8765    port (default 8765)
. (Join-Path $PSScriptRoot 'scripts\windows\env.ps1')

# AMD ROCm leaves hundreds of empty comgr-* folders in TEMP for every separated song. TEMP is <base>\tmp
# (env.ps1), so only Stemroom's own temp folder is touched. Remove the ones that hold no files and are over
# 10 minutes old (a server already running, e.g. start.ps1 run twice, may have just made one).
$cutoff = (Get-Date).AddMinutes(-10)
Get-ChildItem $env:TEMP -Directory -Filter 'comgr-*' -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt $cutoff -and -not (Get-ChildItem $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Select-Object -First 1) } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

Set-Location $App
$port = if ($env:STEMROOM_PORT) { $env:STEMROOM_PORT } else { '8765' }
& (Join-Path $App '.venv\Scripts\uvicorn.exe') server.app:app --host 0.0.0.0 --port $port @args
