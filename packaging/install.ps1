# HydraParse setup (run by HydraParse-Setup-<version>.exe, built with Windows IExpress).
# Per-user install: no admin rights. Projects, databases, lookups and settings live outside the
# install folder and are never touched. Upgrade = run a newer setup.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.IO.Compression.FileSystem

$here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$info    = Get-Content -Raw -Path (Join-Path $here 'setup_info.json') | ConvertFrom-Json
$name    = $info.name
$version = $info.version
$target  = Join-Path $env:LOCALAPPDATA "Programs\$name"
$title   = "$name $version setup"

function Ask($text, $buttons = 'YesNo', $icon = 'Question') {
    return [System.Windows.Forms.MessageBox]::Show($text, $title, $buttons, $icon)
}

try {
    if ((Ask "Install $name $version for this Windows user?`n`nFolder: $target`n`nExisting projects and settings are kept." 'OKCancel' 'Information') -ne 'OK') { exit 1 }

    while (Get-Process -Name $name -ErrorAction SilentlyContinue) {
        if ((Ask "$name is running. Close it (save your project first), then press Retry." 'RetryCancel' 'Warning') -ne 'Retry') { exit 1 }
    }

    # Replace the program folder (it holds only program files)
    if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    [System.IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $here 'HydraParse.zip'), $target)
    $exe = Join-Path $target "$name.exe"
    if (-not (Test-Path $exe)) { throw "The program was not unpacked ($exe missing)." }
    Copy-Item (Join-Path $here 'uninstall.ps1') $target -Force

    # Shortcuts
    $sh = New-Object -ComObject WScript.Shell
    function Make-Link($path) {
        $l = $sh.CreateShortcut($path); $l.TargetPath = $exe; $l.WorkingDirectory = $target
        $l.IconLocation = "$exe,0"; $l.Description = "$name $version"; $l.Save()
    }
    $programs = [Environment]::GetFolderPath('Programs')
    $desktop  = [Environment]::GetFolderPath('Desktop')
    $startup  = [Environment]::GetFolderPath('Startup')
    Make-Link (Join-Path $programs "$name.lnk")
    Make-Link (Join-Path $desktop "$name.lnk")
    $auto = Join-Path $startup "$name.lnk"
    $bat  = Join-Path $target "Start_HydraParse.bat"
    if ((Ask "Start $name automatically when you sign in to Windows?`n`n(Recommended for a PC that does the monitoring. Starts Outlook first, never a second copy. For automatic reboots you can use Task Scheduler instead: see Register_HydraParse_Task.ps1 in the program folder.)") -eq 'Yes') {
        if (Test-Path $bat) {
            $l = $sh.CreateShortcut($auto); $l.TargetPath = $bat; $l.WorkingDirectory = $target
            $l.IconLocation = "$exe,0"; $l.WindowStyle = 7; $l.Description = "Start $name (Outlook first)"; $l.Save()
        } else { Make-Link $auto }
    } elseif (Test-Path $auto) { Remove-Item -Force $auto }

    # Apps & features entry (uninstall)
    $key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$name"
    New-Item -Force -Path $key | Out-Null
    $un = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$target\uninstall.ps1`""
    $vals = @{ DisplayName = $name; DisplayVersion = $version; Publisher = $info.publisher;
               InstallLocation = $target; DisplayIcon = "$exe,0"; UninstallString = $un; NoModify = 1; NoRepair = 1 }
    foreach ($k in $vals.Keys) { New-ItemProperty -Force -Path $key -Name $k -Value $vals[$k] | Out-Null }

    if ((Ask "$name $version is installed.`n`nCheck: run `"$name.exe --selftest`" any time.`n`nStart $name now?") -eq 'Yes') {
        Start-Process -FilePath $exe -WorkingDirectory $target
    }
    exit 0
} catch {
    [System.Windows.Forms.MessageBox]::Show("Setup failed:`n$($_.Exception.Message)", $title, 'OK', 'Error') | Out-Null
    exit 2
}
