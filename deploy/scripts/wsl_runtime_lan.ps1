param(
    [ValidateSet('Check','Apply')][string]$Action='Check',
    [string]$Distro='Ubuntu-24.04',
    [Parameter(Mandatory=$true)][string]$ListenAddress,
    [ValidateRange(1,65535)][int[]]$Ports=@(80)
)
$ErrorActionPreference='Stop'
$parsed=$null
if (-not [Net.IPAddress]::TryParse($ListenAddress,[ref]$parsed) -or $parsed.AddressFamily -ne 'InterNetwork') {
    throw 'ListenAddress must be the current Windows LAN IPv4 address.'
}
if (-not (Get-NetIPAddress -AddressFamily IPv4 | Where-Object IPAddress -eq $ListenAddress)) {
    throw "This Windows host does not own $ListenAddress. Check its current Wi-Fi/Ethernet IPv4 address."
}
$addresses=(& wsl.exe -d $Distro -- ip -4 -o addr show dev eth0) -join ' '
if ($LASTEXITCODE -ne 0) { throw 'Cannot read WSL eth0; check the distribution name.' }
$match=[regex]::Match($addresses,'\binet\s+(\d+(?:\.\d+){3})/')
if (-not $match.Success) { throw 'No WSL eth0 IPv4 address was found.' }
$wslAddress=$match.Groups[1].Value

function Assert-HttpHealth([string]$Address,[int]$Port) {
    $result=& curl.exe --noproxy '*' --connect-timeout 3 --max-time 5 -fsS "http://${Address}:$Port/api/health"
    if ($LASTEXITCODE -ne 0) { throw "Health failed at ${Address}:$Port. Check the server/runtime before editing portproxy." }
    $health=($result -join '') | ConvertFrom-Json
    if ($health.status -ne 'ok') { throw "Unexpected health response at ${Address}:$Port." }
}

Write-Output "Windows=$ListenAddress WSL=$wslAddress distro=$Distro ports=$($Ports -join ',')"
Get-Service iphlpsvc | Select-Object Name,Status
netsh interface portproxy show all
Get-NetTCPConnection -State Listen -LocalPort $Ports -ErrorAction SilentlyContinue |
    Select-Object LocalAddress,LocalPort,OwningProcess
foreach ($port in $Ports) { Assert-HttpHealth $wslAddress $port }
if ($Action -eq 'Check') {
    foreach ($port in $Ports) { Assert-HttpHealth $ListenAddress $port }
    Write-Output 'Windows-to-WSL health passed. Verify the same LAN URL from the load-generator laptop.'
    exit 0
}

$principal=New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Apply requires an Administrator PowerShell on the server laptop.'
}
if ($ListenAddress -eq $wslAddress) { throw 'Windows and WSL addresses match; check mirrored networking instead of creating a forwarding loop.' }
$project=Resolve-Path (Join-Path $PSScriptRoot '../..')
$backupDir=Join-Path $project 'logs/runtime-lan'
New-Item -ItemType Directory -Force $backupDir | Out-Null
$rules=@(netsh interface portproxy show all)
$rules | Set-Content -Encoding UTF8 (Join-Path $backupDir ("portproxy-"+(Get-Date -Format 'yyyyMMdd-HHmmss')+'.txt'))
if ((Get-Service iphlpsvc).Status -ne 'Running') { Start-Service iphlpsvc }
foreach ($port in $Ports) {
    $old=$null
    foreach ($line in $rules) {
        if ($line -match '^\s*([\d.]+)\s+(\d+)\s+([\d.]+)\s+(\d+)\s*$' -and
            $Matches[1] -eq $ListenAddress -and [int]$Matches[2] -eq $port) {
            $old=@{address=$Matches[3];port=[int]$Matches[4]}
        }
    }
    # Re-register only the selected address/port, also repairing a missing listener.
    $null=& netsh interface portproxy delete v4tov4 "listenaddress=$ListenAddress" "listenport=$port" protocol=tcp
    $null=& netsh interface portproxy add v4tov4 "listenaddress=$ListenAddress" "listenport=$port" "connectaddress=$wslAddress" "connectport=$port" protocol=tcp
    if ($LASTEXITCODE -ne 0) {
        if ($old) { $null=& netsh interface portproxy add v4tov4 "listenaddress=$ListenAddress" "listenport=$port" "connectaddress=$($old.address)" "connectport=$($old.port)" protocol=tcp }
        throw "Could not apply forwarding for port $port. Existing rules were recorded in logs/runtime-lan."
    }
    $name="ProgCons-Runtime-$ListenAddress-$port"
    $rule=Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
    if ($rule) {
        $rule | Set-NetFirewallRule -Enabled True -Direction Inbound -Action Allow -Profile Any
        $rule | Get-NetFirewallPortFilter | Set-NetFirewallPortFilter -Protocol TCP -LocalPort $port
        $rule | Get-NetFirewallAddressFilter | Set-NetFirewallAddressFilter -LocalAddress $ListenAddress -RemoteAddress LocalSubnet
    } else {
        New-NetFirewallRule -Name $name -DisplayName $name -Direction Inbound -Action Allow `
          -Protocol TCP -LocalAddress $ListenAddress -LocalPort $port -RemoteAddress LocalSubnet -Profile Any | Out-Null
    }
    Start-Sleep -Seconds 1
    Assert-HttpHealth $ListenAddress $port
}
Write-Output 'Selected LAN ports are ready. Other forwarding rules were retained.'
