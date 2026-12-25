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
& "$Root\.venv\Scripts\pip.exe" install -U -r "$Root\worker\requirements.txt"

# Worker key: keep the same one across re-runs so Vercel never breaks.
$KeyFile = "$Root\data\worker-key.txt"
if (Test-Path $KeyFile) { $Key = (Get-Content $KeyFile -Raw).Trim() }
else {
  $Key = -join ((48..57)+(97..122) | Get-Random -Count 40 | % {[char]$_})
  Set-Content $KeyFile $Key }

# Public HTTPS name from the VPS public IP, free, no domain to buy.
# NEVER use an external "what is my IP" service here: Proton VPN runs on
# this VPS, so ipify etc. return the Proton exit IP, not the AWS IP, and
# Caddy then gets a domain nobody can reach. Ask AWS metadata instead
# (169.254.169.254 is link-local, it does not go through the VPN).
function Get-AwsPublicIp {
  try {
    $token = Invoke-RestMethod -Method Put -TimeoutSec 3 `
      -Headers @{"X-aws-ec2-metadata-token-ttl-seconds"="60"} `
      -Uri "http://169.254.169.254/latest/api/token"
    return (Invoke-RestMethod -TimeoutSec 3 `
      -Headers @{"X-aws-ec2-metadata-token"=$token} `
      -Uri "http://169.254.169.254/latest/meta-data/public-ipv4").Trim()
  } catch {
    try {
      return (Invoke-RestMethod -TimeoutSec 3 `
        -Uri "http://169.254.169.254/latest/meta-data/public-ipv4").Trim()
    } catch { return $null }
  }
}
# Keep an already-correct Caddyfile domain if metadata is unreachable.
$ExistingDomain = $null; $ExistingPort = $null
if (Test-Path "$Root\Caddyfile") {
  $old = Get-Content "$Root\Caddyfile" -Raw
  if ($old -match '([0-9]+-[0-9]+-[0-9]+-[0-9]+\.sslip\.io)') { $ExistingDomain = $Matches[1] }
  if ($old -match 'reverse_proxy\s+127\.0\.0\.1:([0-9]+)') { $ExistingPort = [int]$Matches[1] }
}
$IP = Get-AwsPublicIp
if ($IP -match '^\d+\.\d+\.\d+\.\d+$') {
  $Domain = ($IP -replace '\.','-') + ".sslip.io"
} elseif ($ExistingDomain) {
  Write-Host "AWS metadata unreachable, keeping existing Caddy domain $ExistingDomain"
  $Domain = $ExistingDomain
} else {
  throw "Could not get the AWS public IP from metadata and no existing Caddyfile domain to keep. Not guessing through the VPN."
}
# Port: 8787 unless another app holds it (Cutty's clip_vault_server does
# on this VPS), then 8788. Keep an existing non-8787 choice on re-runs.
function Test-PortFreeForSliver([int]$Port) {
  $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1
  if (-not $conn) { return $true }
  $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" `
    -ErrorAction SilentlyContinue
  return ($proc -and $proc.CommandLine -match 'sliver|worker\.py')
}
$WorkerPort = 8787
if ($ExistingPort -and $ExistingPort -ne 8787) { $WorkerPort = $ExistingPort }
while (-not (Test-PortFreeForSliver $WorkerPort)) {
  Write-Host "Port $WorkerPort is held by another app, trying $($WorkerPort + 1)"
  $WorkerPort++
}
@"
$Domain {
    reverse_proxy 127.0.0.1:$WorkerPort
}
"@ | Set-Content "$Root\Caddyfile"

Write-Host "== Firewall: HTTPS in, worker port stays private =="
foreach ($p in 80,443) {
  if (-not (Get-NetFirewallRule -DisplayName "Sliver $p" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName "Sliver $p" -Direction Inbound `
      -Protocol TCP -LocalPort $p -Action Allow | Out-Null } }

Write-Host "== Auto-start on boot (Scheduled Tasks, restart on crash) =="
$WorkerCmd = "`$env:WORKER_KEY='$Key'; `$env:SLIVER_DATA='$Root\data'; `$env:PORT='$WorkerPort'; " +
  "`$env:WHISPER_MODEL='base'; `$env:SLIVER_CONCURRENCY='1'; `$env:SLIVER_WHISPER_CHUNK='300'; `$env:SLIVER_WHISPER_THREADS='1'; " +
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
  # Re-runs must actually restart, so a fixed Caddyfile/port takes effect.
  Stop-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue
  Start-Sleep 2
  Start-ScheduledTask -TaskName $t.Name }

Start-Sleep 8
Write-Host "`n== Local health =="
try { Invoke-RestMethod http://127.0.0.1:$WorkerPort/health | ConvertTo-Json } catch {
  Write-Host "Worker not up yet, give it a minute, then open https://$Domain/health" }

Write-Host "`n=================================================="
Write-Host "PASTE THESE TWO INTO VERCEL (Muse does this part):"
Write-Host "WORKER_URL=https://$Domain"
Write-Host "WORKER_KEY=$Key"
Write-Host "Also in AWS console, security group: allow inbound 80 + 443."
Write-Host "=================================================="
