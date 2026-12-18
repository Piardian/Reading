$ErrorActionPreference = "Stop"
$readingDir = "C:\Users\piard\Documents\Codex\2026-11-07\https-youtu-be-j-6bhln-d70\outputs\READİNG\reading"
$pythonExe = "C:\Users\piard\AppData\Local\Programs\Python\Python312\python.exe"
Set-Location $readingDir
& $pythonExe "$readingDir\reading_campaign_healthcheck.py"
