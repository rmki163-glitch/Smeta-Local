param(
    [Parameter(Mandatory=$true)][string]$Version,
    [string]$Message = "Release"
)
Set-Location $PSScriptRoot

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
