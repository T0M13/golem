@echo off
title Golem - Stop
powershell.exe -ExecutionPolicy Bypass -NoProfile -File "%~dp0stop.ps1"
powershell.exe -NoProfile -Command "Start-Sleep -Seconds 3"
