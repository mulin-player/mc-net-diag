@echo off
setlocal
set "TEMP=%~dp0.tmp-exe"
set "TMP=%~dp0.tmp-exe"
if not exist "%TEMP%" mkdir "%TEMP%"
"%~dp0MCNetDiag.exe" %*
