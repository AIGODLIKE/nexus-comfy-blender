@echo off
setlocal
chcp 65001 >nul
set "NEXUS_RUNTIME_INSTALLER=%~f0"
where pwsh.exe >nul 2>nul
if %ERRORLEVEL%==0 (
  set "NEXUS_PS=pwsh.exe"
) else (
  set "NEXUS_PS=powershell.exe"
)
"%NEXUS_PS%" -NoProfile -ExecutionPolicy Bypass -Command "$batch=$env:NEXUS_RUNTIME_INSTALLER; $encoding=New-Object System.Text.UTF8Encoding($false); $content=[System.IO.File]::ReadAllText($batch, $encoding); $marker='# POWERSHELL_BEGIN'; $idx=$content.LastIndexOf($marker); if ($idx -lt 0) { Write-Error '安装脚本缺少 PowerShell 段。'; exit 1 }; Invoke-Expression $content.Substring($idx + $marker.Length)"
set "NEXUS_INSTALL_EXIT=%ERRORLEVEL%"
echo.
if "%NEXUS_INSTALL_EXIT%"=="0" (
  echo Runtime package install completed.
) else (
  echo Runtime package install failed. Exit code: %NEXUS_INSTALL_EXIT%
  echo Please send the error output above to the maintainer.
)
if not "%NEXUS_WEB_UI_INSTALLER_NO_PAUSE%"=="1" (
  echo.
  "%NEXUS_PS%" -NoProfile -ExecutionPolicy Bypass -Command "Write-Host '请按任意键退出...'"
  if errorlevel 1 echo Press any key to exit...
  pause >nul
)
exit /b %NEXUS_INSTALL_EXIT%

# POWERSHELL_BEGIN
__POWERSHELL_INSTALLER_SOURCE__
