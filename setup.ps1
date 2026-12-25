param([switch]$DryRun)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if ($DryRun) {
    foreach ($path in 'compose.yml','backend/.env.example','backend/Dockerfile','frontend/user-platform/Dockerfile') {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing installer input $path" }
    }
    return
}
if (!(Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Install Docker Desktop for Windows, start it, then rerun .\setup.cmd.' }
docker compose version
if ($LASTEXITCODE) { throw 'Update Docker Desktop to install Compose v2.' }
docker info *> $null
if ($LASTEXITCODE) { throw 'Start Docker Desktop in Linux containers mode, wait until running, then rerun .\setup.cmd.' }
# Sign-in is off, and older versions can expose a 127.0.0.1 port to other devices.
$engine = "$(docker version --format '{{.Server.Version}}')"
if ($engine -notmatch '^v?(\d+)\.' -or [int]$Matches[1] -lt 28) { throw "This setup runs without sign-in and needs Docker Engine 28.0.0 or newer (found: $engine). Update Docker Desktop, then rerun .\setup.cmd." }
$file = Join-Path $PSScriptRoot 'backend\.env'
if (!(Test-Path $file)) { Copy-Item backend\.env.example $file }
if (!(Select-String -Path $file -Pattern '^\s*ANTHROPIC_API_KEY=["'']?[a-zA-Z0-9_-]+')) {
    $key = $env:ANTHROPIC_API_KEY
    if (!$key) {
        $secret = Read-Host 'Anthropic API key' -AsSecureString
        $key = [Net.NetworkCredential]::new('', $secret).Password
        Remove-Variable secret
    }
    if ($key -notmatch '^[a-zA-Z0-9_-]+$') { throw 'Enter a nonempty Anthropic API key.' }
    [IO.File]::AppendAllText($file, "`nANTHROPIC_API_KEY=$key`n")
    Remove-Variable key
}
docker compose up -d --wait ollama
if ($LASTEXITCODE) { throw 'Ollama startup failed. Run docker compose logs ollama.' }
docker compose exec -T ollama ollama pull nomic-embed-text
if ($LASTEXITCODE) { throw 'Model download failed. Check your connection and rerun setup.' }
docker compose up -d --build --wait
if ($LASTEXITCODE) { throw 'Startup failed. Run docker compose logs.' }
$url = 'http://127.0.0.1:5173'
Invoke-WebRequest "$url/api/health" -UseBasicParsing -TimeoutSec 10 | Out-Null
Write-Host "Open $url"
Start-Process $url
