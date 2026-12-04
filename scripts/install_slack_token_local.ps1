# Install SLACK_BOT_TOKEN on VPS (no interactive paste required).
#
# 1) Create repo-root file .slack-bot-token with ONE line: your xoxb-... token
# 2) Run:  .\scripts\install_slack_token_local.ps1
#
# Or pass token:  .\scripts\install_slack_token_local.ps1 -Token "xoxb-..."
# Or env var:    $env:SLACK_BOT_TOKEN = "xoxb-..."; .\scripts\install_slack_token_local.ps1
param(
    [string]$Token = "",
    [string]$TokenFile = ".slack-bot-token"
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not $Token -and $env:SLACK_BOT_TOKEN) { $Token = $env:SLACK_BOT_TOKEN }
if (-not $Token -and (Test-Path $TokenFile)) {
    $Token = (Get-Content $TokenFile -Raw).Trim()
}
if (-not $Token) {
    @"

No token found. Pick one:

  A) Create file:  $(Join-Path (Get-Location) $TokenFile)
     (single line, xoxb-... only — already gitignored)

  B) Run:  .\scripts\install_slack_token_local.ps1 -Token "xoxb-..."

  C) Set env: `$env:SLACK_BOT_TOKEN = "xoxb-..."; .\scripts\install_slack_token_local.ps1

"@ | Write-Host
    exit 1
}
if ($Token -notmatch '^xox[bap]-') { Write-Warning "Expected xoxb-... bot token" }

$remote = "root@167.88.43.61"
$script = "/root/setup-sniper/analysis/install_slack_token_on_vps.sh"
Write-Host "Installing on VPS and running smoke test..."
$Token | ssh -o BatchMode=yes $remote "bash $script"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Done. Start Track 1:"
Write-Host "  ssh $remote 'bash /root/setup-sniper/analysis/_start_vps_pipeline.sh'"
