@echo off
REM ===========================================================================
REM  deploy_all.cmd - find a Python 3, then hand over to deploy_comic.py
REM
REM  All deployment logic lives in deploy_comic.py.  It is Python because that
REM  is the one language this project can actually execute and test before the
REM  operator runs it; the batch versions could not be, and every bug in them
REM  cost a round trip on the real machine.
REM
REM  This file therefore does exactly one thing: locate a real Python 3.
REM  python.exe on this box is 2.7, so the version is checked, not assumed.
REM ===========================================================================
setlocal EnableDelayedExpansion
set "DIR=%~dp0"

echo [1/3] locating a Python 3
set "PY="
set "PYVER="
call :try "py -3"
if not defined PY call :try "python3"
if not defined PY call :try "python"
if not defined PY call :try "py"
if not defined PY (
  echo.
  echo No Python 3 on this machine ^(python.exe here is 2.7^).
  echo Install Python 3.10+ from python.org and tick "Add python.exe to PATH",
  echo then run this file again.  Verify first with:  py -3 --version
  pause
  exit /b 2
)
echo       using [!PY!] version !PYVER!

echo [2/3] checking the deploy script is next to this file
if not exist "%DIR%deploy_comic.py" (
  echo.
  echo deploy_comic.py is missing from %DIR%
  echo Extract the whole archive, not just this .cmd file.
  pause
  exit /b 2
)

echo [3/3] running the deploy
echo.
%PY% "%DIR%deploy_comic.py" --root F:\apps
set "RC=%ERRORLEVEL%"
echo.
echo deploy exit code: %RC%
if not "%RC%"=="0" (
  echo.
  echo The reason is printed above, and also written to F:\apps\_receipt.json
)
pause
exit /b %RC%

:try
set "CAND=%~1"
set "VT="
for /f "delims=" %%v in ('%CAND% -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "VT=%%v"
if not defined VT goto :eof
for /f "tokens=1 delims=." %%m in ("!VT!") do set "MAJ=%%m"
if "!MAJ!"=="3" (
  set "PY=%CAND%"
  set "PYVER=!VT!"
)
goto :eof
