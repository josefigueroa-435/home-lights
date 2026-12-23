@echo off
:: Puts a "Home Lights" shortcut (with the app's icon) on this user's desktop.
set "HL_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d = $env:HL_DIR.TrimEnd('\');" ^
  "$desk = [Environment]::GetFolderPath('Desktop');" ^
  "$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desk 'Home Lights.lnk'));" ^
  "$s.TargetPath = Join-Path $d 'Home Lights.bat';" ^
  "$s.WorkingDirectory = $d;" ^
  "$s.IconLocation = (Join-Path $d 'homelights.ico') + ',0';" ^
  "$s.WindowStyle = 7;" ^
  "$s.Description = 'Control C by GE (Cync) Bluetooth lights';" ^
  "$s.Save(); Write-Host ('Shortcut created: ' + $s.FullName)"
echo.
pause
