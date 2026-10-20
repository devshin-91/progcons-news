# Read-only monitors in three PowerShell windows. No services or load tests start.
[CmdletBinding()]
param(
    [string]$PythonPath = "",
    [ValidateRange(1, 3600)][int]$Interval = 5,
    [switch]$NoWindows
)
$ErrorActionPreference = "Stop"
$projectDir = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
if (-not $PythonPath) {
    foreach ($candidate in @("venv/Scripts/python.exe", ".venv/Scripts/python.exe")) {
        $localPython = Join-Path $projectDir $candidate
        if (Test-Path $localPython) { $PythonPath = $localPython; break }
    }
    if (-not $PythonPath) { $PythonPath = (Get-Command python -ErrorAction Stop).Source }
}
$PythonPath = (Resolve-Path $PythonPath).Path
& $PythonPath -c "import psutil"
if ($LASTEXITCODE -ne 0) { throw 'Install dependencies: python -m pip install -e ".[monitor]"' }
$stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssfffZ")
$outputDir = Join-Path $projectDir "logs/performance/$stamp"
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null
$scriptPath = Join-Path $projectDir "scripts/monitor_windows.py"
Write-Host "Snapshots: $outputDir"
if ($NoWindows) {
    & $PythonPath $scriptPath --view all --interval $Interval --output (Join-Path $outputDir "all.jsonl")
    exit $LASTEXITCODE
}
function Quote-Literal([string]$Value) { return "'" + $Value.Replace("'", "''") + "'" }
foreach ($view in @("host", "containers", "logs")) {
    $command = "Set-Location -LiteralPath " + (Quote-Literal $projectDir) + "; & " +
        (Quote-Literal $PythonPath) + " " + (Quote-Literal $scriptPath) +
        " --view $view --interval $Interval"
    if ($view -ne "logs") {
        $command += " --output " + (Quote-Literal (Join-Path $outputDir "$view.jsonl"))
    }
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-EncodedCommand", $encoded)
}
Write-Host "Stop each monitor with Ctrl+C. Services keep running."
