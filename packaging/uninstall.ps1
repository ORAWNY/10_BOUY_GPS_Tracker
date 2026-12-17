# HydraParse uninstaller (registered in Windows Settings > Apps). Removes the program folder,
# shortcuts and the Apps entry. Projects, databases, lookups and settings are kept.
Add-Type -AssemblyName System.Windows.Forms
$name   = 'HydraParse'
$target = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([System.Windows.Forms.MessageBox]::Show("Remove $name from this PC?`n`nYour projects, databases and settings are kept.",
        "Uninstall $name", 'OKCancel', 'Question') -ne 'OK') { exit 1 }
while (Get-Process -Name $name -ErrorAction SilentlyContinue) {
    if ([System.Windows.Forms.MessageBox]::Show("$name is running. Close it, then press Retry.", "Uninstall $name",
            'RetryCancel', 'Warning') -ne 'Retry') { exit 1 }
}
foreach ($f in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'),
                 [Environment]::GetFolderPath('Startup'))) {
    $l = Join-Path $f "$name.lnk"; if (Test-Path $l) { Remove-Item -Force $l }
}
Remove-Item -Force -Recurse "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$name" -ErrorAction SilentlyContinue
# The folder holds this script: delete it after this process ends
Start-Process -WindowStyle Hidden -FilePath cmd.exe -ArgumentList "/c timeout /t 2 /nobreak >nul & rmdir /s /q `"$target`""
[System.Windows.Forms.MessageBox]::Show("$name was removed.", "Uninstall $name", 'OK', 'Information') | Out-Null
