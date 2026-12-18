param(
    [Parameter(Mandatory=$true)][string]$Version,
    [string]$Message = "Release",
    [switch]$Build
)
Set-Location $PSScriptRoot

# 0. Rebuild exe from source (with -Build flag)
if ($Build) {
    $running = Get-Process | Where-Object { $_.Path -like "$PSScriptRoot\*" }
    if ($running) { throw "CLOSE THE RUNNING APP FIRST: " + (($running | Select-Object -ExpandProperty Name) -join ", ") }
    Push-Location source
    if (Test-Path .\.venv\Scripts\python.exe) {
        .\.venv\Scripts\python.exe -m PyInstaller build.spec --noconfirm
    } else {
        pyinstaller build.spec --noconfirm
    }
    $buildExit = $LASTEXITCODE
    Pop-Location
    if ($buildExit -ne 0) { throw "PyInstaller build failed - release aborted" }
    Copy-Item .\source\dist\*\* .\ -Recurse -Force
    if (-not $?) { throw "Copy failed - release aborted" }
}

# 1. Commit source changes if any
git add -A
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -m "$Message (v$Version)"
    git push origin main
}

# 2. Tag and push
git tag -a "v$Version" -m "$Message"
git push origin "v$Version"

# 3. Zip the build: exe + _internal + bat
$zip = "smeta-v$Version.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path "*.exe", "_internal", "*.bat" -DestinationPath $zip

# 4. Create GitHub release with the archive
gh release create "v$Version" $zip --title "v$Version" --notes "$Message"

Remove-Item $zip
Write-Host "Done: https://github.com/rmki163-glitch/Smeta-Local/releases/tag/v$Version"
