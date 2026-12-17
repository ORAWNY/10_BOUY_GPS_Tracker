<#
  Creates the Task Scheduler entry that starts HydraParse when this Windows user signs in
  (including the automatic sign-in after a reboot). Runs Start_HydraParse.bat from this folder.

  Usage (PowerShell, in the HydraParse folder):
      powershell -ExecutionPolicy Bypass -File .\Register_HydraParse_Task.ps1            # create / update
      powershell -ExecutionPolicy Bypass -File .\Register_HydraParse_Task.ps1 -Remove    # delete
  If Windows answers "Access is denied", run the same command in PowerShell opened as administrator
  (the task still runs as you, not as administrator).
#>
param([switch]$Remove, [string]$TaskName = "HydraParse - start at sign-in")
$ErrorActionPreference = "Stop"
$bat = Join-Path $PSScriptRoot "Start_HydraParse.bat"
$user = "$env:USERDOMAIN\$env:USERNAME"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed task '$TaskName'."
    exit 0
}
if (-not (Test-Path $bat)) { throw "Start_HydraParse.bat not found next to this script ($bat)." }

$action    = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"`"$bat`"`"" -WorkingDirectory $PSScriptRoot
$trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = "PT30S"
# Interactive: HydraParse and Outlook need your desktop session (they cannot run while nobody is signed in)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
             -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Starts Outlook and HydraParse after sign-in (log: %LOCALAPPDATA%\HydraParse\startup.log)" -Force | Out-Null
Write-Host "Task '$TaskName' created for ${user}: runs $bat at sign-in."
Write-Host "Test it now:  Start-ScheduledTask -TaskName '$TaskName'"
