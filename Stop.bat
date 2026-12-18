Get-Process | Where-Object { $_.Path -like "D:\Work\Смета\*" } | Stop-Process -Force
pause 60