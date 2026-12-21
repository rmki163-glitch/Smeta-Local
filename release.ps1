param(
    [Parameter(Mandatory=$true)][string]$Version,
    [string]$Message = "Release",
    [switch]$Build
)
Set-Location $PSScriptRoot

# Version guard: show last release and refuse reused numbers
git fetch origin --tags --quiet 2>$null
$last = git tag -l "v*" | ForEach-Object { $_ -replace '^v','' } | ForEach-Object { $v = $null; [version]::TryParse($_, [ref]$v) | Out-Null; $v } | Sort-Object | Select-Object -Last 1
if ($last) { Write-Host "Last released version: v$last" }
if (git tag -l "v$Version") { throw "Version v$Version already exists - choose a newer one (last: v$last)" }

# 0. Rebuild exe from source (with -Build flag)
if ($Build) {
    $running = Get-Process | Where-Object { $_.Path -like "$PSScriptRoot\*" }
    if ($running) {
        Write-Host "Closing running app: $(($running | Select-Object -ExpandProperty Name) -join ', ') ..."
        $running | Stop-Process -Force
        Start-Sleep -Seconds 2
    }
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
