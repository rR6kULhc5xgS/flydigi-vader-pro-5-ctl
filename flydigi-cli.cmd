@echo off
rem Runs flydigi-cli with whichever Python is installed. Each candidate is
rem really run, because "python" can be the Microsoft Store stub, which exists
rem on PATH but only prints an advert and fails.
setlocal
set "FLYDIGI_PY="
set "FLYDIGI_CHECK=import sys; sys.exit(sys.version_info < (3, 11))"
py -3 -c "%FLYDIGI_CHECK%" >nul 2>&1 && set "FLYDIGI_PY=py -3"
if not defined FLYDIGI_PY python -c "%FLYDIGI_CHECK%" >nul 2>&1 && set "FLYDIGI_PY=python"
if not defined FLYDIGI_PY (
    echo error: Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ 1>&2
    exit /b 1
)
%FLYDIGI_PY% "%~dp0flydigi-cli" %*
