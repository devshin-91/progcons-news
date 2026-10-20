param(
    [Parameter(Mandatory = $true)][string]$JavaExe,
    [Parameter(Mandatory = $true)][string]$WarPath,
    [string]$StateDirectory = 'C:\ngrinder\state',
    [int]$Port = 8080
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $JavaExe -PathType Leaf)) { throw 'Java executable not found.' }
if (-not (Test-Path -LiteralPath $WarPath -PathType Leaf)) { throw 'Controller WAR not found.' }
if ($Port -lt 1024 -or $Port -gt 65535) { throw 'Use a local controller port in 1024..65535.' }
# Java 17 cannot compile this release's bundled Groovy 3.0.5 scripts reliably.
$probeInfo = New-Object System.Diagnostics.ProcessStartInfo
$probeInfo.FileName = $JavaExe
$probeInfo.Arguments = '-version'
$probeInfo.UseShellExecute = $false
$probeInfo.RedirectStandardError = $true
$probeInfo.RedirectStandardOutput = $true
$probe = [System.Diagnostics.Process]::Start($probeInfo)
$version = $probe.StandardError.ReadToEnd() + $probe.StandardOutput.ReadToEnd()
$probe.WaitForExit()
if ($probe.ExitCode -ne 0) { throw 'Could not run Java version probe.' }
$probe.Dispose()
if ($version -notmatch 'version "11\.') { throw 'Select a JDK 11 java.exe explicitly.' }
if ($WarPath -match '\s' -or $StateDirectory -match '\s') {
    throw 'Use paths without spaces for nGrinder WAR and state, e.g. C:\ngrinder.'
}
$resolvedWar = (Resolve-Path -LiteralPath $WarPath).Path
New-Item -ItemType Directory -Force -Path $StateDirectory | Out-Null
$systemConf = Join-Path $StateDirectory 'system.conf'
$settings = if (Test-Path -LiteralPath $systemConf) { Get-Content -LiteralPath $systemConf } else { @() }
$existingHost = @($settings | Where-Object { $_ -match '^\s*controller\.host\s*=' })
if ($existingHost.Count -gt 0 -and ($existingHost | Where-Object { $_ -notmatch '^\s*controller\.host\s*=\s*127\.0\.0\.1\s*$' })) {
    throw 'This local-only setup needs controller.host=127.0.0.1. Choose a new StateDirectory for this setup.'
}
if ($existingHost.Count -eq 0) {
    Add-Content -LiteralPath $systemConf -Value "`r`ncontroller.host=127.0.0.1" -Encoding ASCII
}
$temporary = Join-Path $StateDirectory 'tmp'
New-Item -ItemType Directory -Force -Path $temporary | Out-Null
Write-Host "Controller UI: http://127.0.0.1:$Port/"
Write-Host 'Run the matching downloaded agent in a separate PowerShell window.'
& $JavaExe '-Xms256m' '-Xmx768m' "-Djava.io.tmpdir=$temporary" '-Dserver.address=127.0.0.1' '-jar' $resolvedWar '--ngrinder-home' $StateDirectory '--port' $Port
exit $LASTEXITCODE
