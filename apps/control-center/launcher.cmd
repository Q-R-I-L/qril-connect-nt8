@echo off
rem The control centre launcher: the target a shortcut points at.
rem
rem All of the work is `qrconnect agent` (qril_connect/agent.py): resolve the roots from the
rem configuration, bind the loopback port, mint one single-use pairing URL, open it, and stop the
rem server when this window closes. Nothing is decided here — a second launcher that owned any
rem logic would drift from the CLI, and the visible symptom would be two different ports.
rem
rem With the packaged build, point the shortcut at qril-connect-agent.exe instead; this file is for
rem an installation that has the wheel (pip install qril-connect).
qrconnect agent %*
if errorlevel 1 pause
