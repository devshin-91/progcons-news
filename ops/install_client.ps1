# Native Windows prerequisite check; -Apply installs only the OpenSSH Client feature.
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') {
    Write-Error 'Use install_client.sh on Ubuntu. This bootstrap is for native Windows.'
    exit 1
}
$hasPython = [bool](Get-Command py -ErrorAction SilentlyContinue) -or [bool](Get-Command python -ErrorAction SilentlyContinue)
$hasSsh = [bool](Get-Command ssh.exe -ErrorAction SilentlyContinue)
if (-not $Apply) {
    [ordered]@{ mode='plan'; pythonCommandFound=$hasPython; openSshClientFound=$hasSsh; installsServer=$false } | ConvertTo-Json
    exit 0
}
if (-not $hasSsh) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Error 'OpenSSH Client is missing. Run install_client.ps1 -Apply from an Administrator PowerShell.'
        exit 1
    }
    Add-WindowsCapability -Online -Name 'OpenSSH.Client~~~~0.0.1.0' | Out-Null
}
if (-not $hasPython) {
    Write-Error 'Install Python 3.11+ (tested baseline: 3.12) from python.org, reopen the terminal, then run ops/ops.py doctor.'
    exit 1
}
Write-Output 'Client prerequisites checked. Confirm the actual Python version with ops/ops.py doctor.'
