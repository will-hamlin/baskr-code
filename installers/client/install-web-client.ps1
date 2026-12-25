# Builds the baskr web client from this checkout, then serves it on this computer.
param(
    # Offer to connect to this baskr server when the client opens.
    [string]$Server,
    [ValidateRange(0, 65535)][int]$Port = 4173,
    # Do not open a browser.
    [switch]$NoOpen,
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

foreach ($path in 'frontend\user-platform\package-lock.json', 'installers\client\serve-web-client.mjs') {
    if (!(Test-Path -LiteralPath (Join-Path $root $path) -PathType Leaf)) { throw "Missing installer input $path." }
}
if (!(Get-Command node -ErrorAction SilentlyContinue) -or !(Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    throw 'Install Node.js 20.19 or newer from https://nodejs.org, then rerun this script.'
}
$version = [version]((& node --version) -replace '^v' -replace '-.*$')
if (!($version -ge [version]'22.12' -or ($version.Major -eq 20 -and $version.Minor -ge 19))) {
    throw "Node.js $version is not supported. Use 20.19 or newer in the 20 series, or 22.12 or newer."
}

$serveArguments = @('installers/client/serve-web-client.mjs', '--port', "$Port")
if ($PSBoundParameters.ContainsKey('Server')) {
    # Stop on a bad address before the slow steps. Only the bare origin that
    # comes back is used and printed from here on.
    $origin = & node (Join-Path $root 'installers\client\serve-web-client.mjs') '--validate-server' $Server
    if ($LASTEXITCODE -or !$origin) { throw 'Nothing was installed. Correct -Server, then rerun this script.' }
    $serveArguments += @('--server', "$origin")
}
if (!$NoOpen) { $serveArguments += '--open' }

Invoke-Step 'frontend\user-platform' 'npm.cmd' @('ci')
Invoke-Step 'frontend\user-platform' 'npm.cmd' @('run', 'build')
Invoke-Step '.' 'node' $serveArguments
