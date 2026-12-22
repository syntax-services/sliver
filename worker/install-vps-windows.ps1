# Sliver worker install for Victor's Windows VPS (AWS t3.small).
# In RDP: open PowerShell as Administrator, paste ONE line:
#   irm https://raw.githubusercontent.com/syntax-services/sliver/main/worker/install-vps-windows.ps1 | iex
# It prints WORKER_URL + WORKER_KEY at the end. Muse pastes those into
# Vercel; Victor copies nothing else. Re-running updates the code.
$ErrorActionPreference = "Stop"
$Root = "C:\sliver"

Write-Host "== Installing Python, ffmpeg, Node, Git, Caddy (winget) =="
foreach ($id in @("Python.Python.3.12","Gyan.FFmpeg","OpenJS.NodeJS.LTS","Git.Git","CaddyServer.Caddy")) {
  winget install --id $id -e --silent --accept-source-agreements --accept-package-agreements
}
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")

Write-Host "== Getting Sliver code =="
if (Test-Path "$Root\.git") { git -C $Root pull } else {
  git clone https://github.com/syntax-services/sliver $Root }
New-Item -ItemType Directory -Force "$Root\data" | Out-Null

Write-Host "== Python environment =="
if (-not (Test-Path "$Root\.venv\Scripts\python.exe")) {
  python -m venv "$Root\.venv" }
& "$Root\.venv\Scripts\pip.exe" install -U pip
& "$Root\.venv\Scripts\pip.exe" install -r "$Root\worker\requirements.txt"

# Worker key: keep the same one across re-runs so Vercel never breaks.
$KeyFile = "$Root\data\worker-key.txt"
if (Test-Path $KeyFile) { $Key = (Get-Content $KeyFile -Raw).Trim() }
else {
  $Key = -join ((48..57)+(97..122) | Get-Random -Count 40 | % {[char]$_})
  Set-Content $KeyFile $Key }

# Public HTTPS name from the VPS public IP, free, no domain to buy.
$IP = (Invoke-RestMethod https://api.ipify.org).Trim()
$Domain = ($IP -replace '\.','-') + ".sslip.io"
@"
$Domain {
    reverse_proxy 127.0.0.1:8787
}
"@ | Set-Content "$Root\Caddyfile"

Write-Host "== Firewall: HTTPS in, worker port stays private =="
foreach ($p in 80,443) {
  if (-not (Get-NetFirewallRule -DisplayName "Sliver $p" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName "Sliver $p" -Direction Inbound `
      -Protocol TCP -LocalPort $p -Action Allow | Out-Null } }

Write-Host "== Auto-start on boot (Scheduled Tasks, restart on crash) =="
$WorkerCmd = "`$env:WORKER_KEY='$Key'; `$env:SLIVER_DATA='$Root\data'; " +
  "`$env:WHISPER_MODEL='base.en'; `$env:SLIVER_CONCURRENCY='1'; " +
  "Set-Location '$Root\worker'; & '$Root\.venv\Scripts\python.exe' worker.py"
foreach ($t in @(@{Name="SliverWorker"; Cmd=$WorkerCmd},
                 @{Name="SliverCaddy";  Cmd="caddy run --config $Root\Caddyfile"})) {
  $action  = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -Command `"$($t.Cmd)`""
  $trigger = New-ScheduledTaskTrigger -AtStartup
  $set     = New-ScheduledTaskSettingsSet -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
  Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger `
    -Settings $set -User "SYSTEM" -RunLevel Highest -Force | Out-Null
  Start-ScheduledTask -TaskName $t.Name }

Start-Sleep 8
Write-Host "`n== Local health =="
try { Invoke-RestMethod http://127.0.0.1:8787/health | ConvertTo-Json } catch {
  Write-Host "Worker not up yet, give it a minute, then open https://$Domain/health" }

Write-Host "`n=================================================="
Write-Host "PASTE THESE TWO INTO VERCEL (Muse does this part):"
Write-Host "WORKER_URL=https://$Domain"
Write-Host "WORKER_KEY=$Key"
Write-Host "Also in AWS console, security group: allow inbound 80 + 443."
Write-Host "=================================================="
