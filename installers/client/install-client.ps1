# Builds the baskr desktop client from this checkout, then starts it.
param(
    # Build an installer for Windows instead of starting the client.
    [switch]$BuildInstaller,
    # Check the requirements and print the steps without running them.
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function Invoke-Step([string]$Directory, [string]$Command, [string[]]$Arguments) {
    Write-Host "[$Directory] $($Command -replace '\.cmd$') $($Arguments -join ' ')"
    if ($DryRun) { return }
    Push-Location -LiteralPath (Join-Path $root $Directory)
    try {
        & $Command @Arguments
        if ($LASTEXITCODE) { throw "$Command $($Arguments -join ' ') failed with exit code $LASTEXITCODE." }
    } finally {
        Pop-Location
    }
}

foreach ($path in 'frontend\user-platform\package-lock.json', 'client\desktop\package-lock.json', 'client\desktop\electron-builder.yml') {
    if (!(Test-Path -LiteralPath (Join-Path $root $path) -PathType Leaf)) { throw "Missing installer input $path." }
}
if (!(Get-Command node -ErrorAction SilentlyContinue) -or !(Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    throw 'Install Node.js 22.12 or newer from https://nodejs.org, then rerun this script.'
}
$version = [version]((& node --version) -replace '^v' -replace '-.*$')
if ($version -lt [version]'22.12') { throw "Node.js $version is too old. Electron needs 22.12 or newer." }

Invoke-Step 'frontend\user-platform' 'npm.cmd' @('ci')
Invoke-Step 'frontend\user-platform' 'npm.cmd' @('run', 'build')
Invoke-Step 'client\desktop' 'npm.cmd' @('ci')
Invoke-Step 'client\desktop' 'npm.cmd' @('run', 'build')
if ($BuildInstaller) {
    Invoke-Step 'client\desktop' 'npm.cmd' @('run', 'dist:win')
    if (!$DryRun) { Write-Host 'The installers are in client\desktop\release.' }
} else {
    Invoke-Step 'client\desktop' 'npx.cmd' @('--no-install', 'electron', '.')
}
