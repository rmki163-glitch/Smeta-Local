@echo off
cd /d "%~dp0"
echo ============================================
echo    SMETA - RELEASE
echo ============================================
echo.
echo Released versions:
git tag -l "v*" --sort=v:refname
echo.
set /p VERSION="New version: "
if "%VERSION%"=="" (
    echo No version - cancelled.
    pause
    exit /b
)
set /p MESSAGE="Change description: "
if "%MESSAGE%"=="" set MESSAGE=Release %VERSION%
set /p BUILD="Rebuild exe? (Enter=Yes, N=No): "
echo.
if /i "%BUILD%"=="N" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0release.ps1" -Version %VERSION% -Message "%MESSAGE%"
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0release.ps1" -Version %VERSION% -Message "%MESSAGE%" -Build
)
echo.
pause
