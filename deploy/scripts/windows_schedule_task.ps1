param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('install', 'status', 'remove')]
    [string]$Action,
    [Parameter(Mandatory = $true)]
    [string]$TaskName,
    [Parameter(Mandatory = $true)]
    [string]$ProjectRoot,
    [Parameter(Mandatory = $true)]
    [string]$Python
)

$ErrorActionPreference = 'Stop'
$arguments = '-m progcons.cli background start schedule'
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

if ($null -ne $existing) {
    $actions = @($existing.Actions)
    $configured = $false
    if ($actions.Count -eq 1) {
        $taskExecutable = [string]$actions[0].Execute
        $taskArguments = [string]$actions[0].Arguments
        $taskDirectory = [string]$actions[0].WorkingDirectory
        $trimChars = [char[]]@('\', '/')
        $configured = (
            $taskArguments -eq $arguments -and
            $taskDirectory.TrimEnd($trimChars) -eq $ProjectRoot.TrimEnd($trimChars)
        )
    }
    if (-not $configured) {
        throw "Task $TaskName already exists with a different action; no changes made."
    }
}

switch ($Action) {
    'install' {
        if ($null -ne $existing) {
            if ($taskExecutable.Trim('"') -ne $Python) {
                throw "[$TaskName] Python path changed. Run windows-task remove, then install."
            }
            Write-Output "[$TaskName] Already installed for $ProjectRoot"
            break
        }
        $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $taskAction = New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $ProjectRoot
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable
        Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $trigger -Principal $principal -Settings $settings -Description 'Start ProgCons scheduler at user logon' | Out-Null
        Write-Output "[$TaskName] Installed for logon of $user. Next logon starts the scheduler."
    }
    'status' {
        if ($null -eq $existing) {
            Write-Output "[$TaskName] Not installed."
        } else {
            $info = Get-ScheduledTaskInfo -TaskName $TaskName
            Write-Output "[$TaskName] $($existing.State); last result=$($info.LastTaskResult); python=$taskExecutable; $ProjectRoot"
        }
    }
    'remove' {
        if ($null -eq $existing) {
            Write-Output "[$TaskName] Not installed."
        } else {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Output "[$TaskName] Removed. An already running scheduler must be stopped separately."
        }
    }
}
