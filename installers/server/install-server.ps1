# Start the baskr Server installer. All arguments are passed through.
# Keep this file compatible with Windows PowerShell 5.1.
$installer = Join-Path $PSScriptRoot 'server_installer.py'
$candidates = @(
    @{ Command = 'py'; Prefix = @('-3') },
    @{ Command = 'python'; Prefix = @() },
    @{ Command = 'python3'; Prefix = @() }
)
foreach ($candidate in $candidates) {
    $command = $candidate.Command
    $prefix = $candidate.Prefix
    if (-not (Get-Command $command -CommandType Application -ErrorAction SilentlyContinue)) { continue }
    # The Microsoft Store placeholder for python exits with an error here.
    & $command @prefix -c 'import sys; sys.exit(sys.version_info < (3, 11))' *> $null
    if ($LASTEXITCODE -ne 0) { continue }
    & $command @prefix $installer @args
    exit $LASTEXITCODE
}
Write-Host 'The baskr Server installer needs Python 3.11 or newer.'
Write-Host 'Run: winget install Python.Python.3.13'
Write-Host 'Or download it from https://www.python.org/downloads/, then open a new terminal and try again.'
exit 1
