# PowerShell 5.1+ / PowerShell 7. This file only selects Python and forwards argv.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $projectRoot 'venv\Scripts\python.exe'
$entry = Join-Path $PSScriptRoot 'ops.py'
if ($env:PROGCONS_OPS_PYTHON) {
    & $env:PROGCONS_OPS_PYTHON -X utf8 $entry @args
} elseif (Test-Path -LiteralPath $venvPython -PathType Leaf) {
    & $venvPython -X utf8 $entry @args
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 -X utf8 $entry @args
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python -X utf8 $entry @args
} else {
    Write-Error 'Python 3.11+ is required. Install Python, or run the Ubuntu wrapper inside WSL.'
    exit 1
}
exit $LASTEXITCODE
