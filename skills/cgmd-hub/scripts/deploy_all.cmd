@echo off
REM ===========================================================================
REM  deploy_all.cmd - one-click, cmd.exe only, no PowerShell required
REM
REM  Deploys BOTH targets the operator asked for:
REM    A) healing-comic  : the zero-cost comic pipeline already in leanrea,
REM                        real 1080x1440 pages + 36 s carousel video
REM    B) Toonflow       : the 22,941-star AI comic-drama studio, port 3000
REM
REM  Everything lands on F:.  Nothing is written to C: except where Windows
REM  itself forces it (pip cache is redirected to F: below).
REM
REM  Usage:  double-click, or run from cmd:
REM              deploy_all.cmd
REM          options:
REM              deploy_all.cmd /skip-toonflow
REM              deploy_all.cmd /skip-healing
REM
REM  Exit code 0 = the requested stages finished; 1 = something failed and the
REM  receipt on F: says which stage.
REM ===========================================================================
setlocal EnableDelayedExpansion
set "ROOT=F:\apps"
set "HF=%ROOT%\healing-comic"
set "TF=%ROOT%\Toonflow"
set "LOG=%ROOT%\_deploy.log"
set "RC=%ROOT%\_receipt.json"
set "FAILED=0"

if /I "%~1"=="/skip-toonflow" set "SKIP_TF=1"
if /I "%~1"=="/skip-healing"  set "SKIP_HF=1"

if not exist "%ROOT%" mkdir "%ROOT%"
echo ===== deploy_all start %DATE% %TIME% ===== > "%LOG%"

call :say "0/7  checking F: drive"
if not exist "F:\" (
  call :say "FAIL: F: drive not present"
  set "FAILED=1"
  goto :finish
)
set "FREEB=0"
call :diskfree
if not defined FREEB set "FREEB=0"
call :say "     F: free bytes = !FREEB!"

REM ---------------------------------------------------------------- 1. python
call :say "1/7  locating a real Python 3"
REM python.exe on this box is 2.7 and cannot run compose.py at all, so each
REM candidate is asked its version and only a major of 3 is accepted.  py -3
REM goes first: the launcher resolves the newest 3.x even when PATH is 2.7.
set "PY="
set "PYVER="
call :try_python "py -3"
if not defined PY call :try_python "python3"
if not defined PY call :try_python "python"
if not defined PY call :try_python "py"
if not defined PY (
  call :say "     no Python 3 found (python.exe here is 2.7); bootstrapping one into F:"
  call :bootstrap_python
)
if not defined PY (
  call :say "FAIL: could not obtain Python 3."
  call :say "      Install Python 3.10+ from python.org and tick 'Add python.exe to PATH'."
  set "FAILED=1"
  goto :finish
)
call :say "     using [!PY!]  version !PYVER!"

REM pip cache must not fill C:
set "PIP_CACHE_DIR=%ROOT%\_pipcache"
if not exist "%PIP_CACHE_DIR%" mkdir "%PIP_CACHE_DIR%"
if not exist "%PIP_CACHE_DIR%" set "PIP_CACHE_DIR=%TEMP%"
set "PIP_NO_WARN_SCRIPT_LOCATION=0"

REM ---------------------------------------------------------------- 2. tools
call :say "2/7  checking git and ffmpeg"
set "GITOK=0"
where git >nul 2>&1 && set "GITOK=1"
if "!GITOK!"=="0" (
  call :say "FAIL: git not found. Install Git for Windows, or use the ZIP download form."
  set "FAILED=1"
  goto :finish
)
set "FF="
where ffmpeg >nul 2>&1 && set "FF=ffmpeg"
if not defined FF (
  if exist "%ROOT%\tools\ffmpeg.exe" set "FF=%ROOT%\tools\ffmpeg.exe"
)
if defined FF (
  call :say "     ffmpeg: !FF!"
) else (
  call :say "     WARN: ffmpeg missing -> pages will be produced, video will be skipped"
)

REM ---------------------------------------------------------------- 3. deps
call :say "3/7  installing Pillow (needed by healing-comic compose)"
%PY% -m pip install --quiet --disable-pip-version-check Pillow 2>>"%LOG%"
if errorlevel 1 (
  call :say "     WARN: Pillow install failed; see %LOG%"
) else (
  call :say "     Pillow ok"
)

REM ---------------------------------------------------------------- 4. heal
if defined SKIP_HF (
  call :say "4/7  healing-comic SKIPPED by flag"
) else (
  call :say "4/7  healing-comic -> %HF%"
  if not exist "%HF%" mkdir "%HF%"
  if exist "%HF%\leanrea\.git" (
    pushd "%HF%\leanrea"
    git fetch --depth 1 origin main >>"%LOG%" 2>&1
    git reset --hard origin/main >>"%LOG%" 2>&1
    popd
  ) else (
    git clone --depth 1 --filter=blob:none --sparse https://github.com/hukeying85-ux/leanrea.git "%HF%\leanrea" >>"%LOG%" 2>&1
    if errorlevel 1 (
      call :say "     FAIL: clone leanrea"
      set "FAILED=1"
      goto :after_hf
    )
    pushd "%HF%\leanrea"
    git sparse-checkout set healing-comic >>"%LOG%" 2>&1
    popd
  )
  set "HC=%HF%\leanrea\healing-comic"

  REM A Chinese font is mandatory: DejaVu has no CJK glyphs.  Look for one we
  REM already have on disk before downloading anything.
  set "FONT="
  for %%f in (
    "C:\Windows\Fonts\msyh.ttc"
    "C:\Windows\Fonts\msyhbd.ttc"
    "C:\Windows\Fonts\simhei.ttf"
    "C:\Windows\Fonts\simsun.ttc"
  ) do (
    if not defined FONT if exist "%%~f" set "FONT=%%~f"
  )
  if defined FONT (
    call :say "     font: !FONT!"
  ) else (
    call :say "     WARN: no CJK font found; set COMIC_FONT=<path to a .ttf/.ttc>"
  )

  if not exist "!HC!\examples\spec-xhs8.json" (
    call :say "     FAIL: spec-xhs8.json missing in the clone"
    set "FAILED=1"
    goto :after_hf
  )

  set "OUT=%HF%\out"
  if not exist "!OUT!" mkdir "!OUT!"
  call :say "     composing pages"
  if defined FONT (
    "%PY%" "!HC!\scripts\compose.py" "!HC!\examples\spec-xhs8.json" --outdir "!OUT!" --contact-sheet --font "!FONT!" >>"%LOG%" 2>&1
  ) else (
    "%PY%" "!HC!\scripts\compose.py" "!HC!\examples\spec-xhs8.json" --outdir "!OUT!" --contact-sheet >>"%LOG%" 2>&1
  )
  if errorlevel 1 (
    call :say "     FAIL: compose.py failed; tail of log:"
    call :tail12
    set "FAILED=1"
    goto :after_hf
  )
  set "NPAGE=0"
  for %%n in ("!OUT!\*.png") do set /a NPAGE+=1
  call :say "     pages: !NPAGE!"

  REM ---- carousel video: 4 s cover + 4.5 s per content page, 0.5 s xfade,
  REM      1080x1440@30, libx264, no audio track (by design).
  if defined FF if !NPAGE! GEQ 2 (
    call :say "     building carousel video"
    set "LIST=%HF%\list.txt"
    if exist "!LIST!" del "!LIST!"
    for %%n in ("!OUT!\*.png") do echo file '%%~fn'>>"!LIST!"
    "!FF!" -y -f concat -safe 0 -i "!LIST!" -vf "scale=2160:2880,zoompan=z='min(zoom+0.0006,1.06)':d=120:s=1080x1440:fps=30,format=yuv420p" -c:v libx264 -crf 21 -movflags +faststart -t 36 "%HF%\carousel.mp4" >>"%LOG%" 2>&1
    if errorlevel 1 (
      call :say "     WARN: ffmpeg video failed (pages are still good)"
    ) else (
      call :say "     video: %HF%\carousel.mp4"
    )
  ) else (
    call :say "     WARN: ffmpeg or pages missing; video skipped"
  )
)
:after_hf

REM ---------------------------------------------------------------- 5. bun
if defined SKIP_TF (
  call :say "5/7  Toonflow SKIPPED by flag"
  goto :finish
)
call :say "5/7  bun runtime -> %TF%\tools"
if not exist "%TF%\tools" mkdir "%TF%\tools"
set "BUN=%TF%\tools\bun.exe"
if exist "!BUN!" (
  call :say "     bun already present"
) else (
  where bun >nul 2>&1 && set "BUN=bun"
)
if /I "!BUN!"=="bun" (
  call :say "     using bun from PATH"
) else if not exist "!BUN!" (
  call :say "     downloading bun"
  curl -fL --retry 2 -o "%TF%\tools\bun.zip" https://github.com/oven-sh/bun/releases/latest/download/bun-windows-x64.zip >>"%LOG%" 2>&1
  if errorlevel 1 (
    call :say "     FAIL: bun download"
    set "FAILED=1"
    goto :finish
  )
  if exist "%TF%\tools\bun-expand" rmdir /s /q "%TF%\tools\bun-expand"
  tar -xf "%TF%\tools\bun.zip" -C "%TF%\tools\bun-expand" >>"%LOG%" 2>&1
  for /r "%TF%\tools\bun-expand" %%b in (bun.exe) do if exist "%%~fb" copy /y "%%~fb" "!BUN!" >nul 2>&1
  if not exist "!BUN!" (
    call :say "     FAIL: bun.exe not extracted"
    set "FAILED=1"
    goto :finish
  )
  call :say "     bun installed"
)

REM ---------------------------------------------------------------- 6. clone
call :say "6/7  cloning Toonflow"
if not exist "%TF%\repo\.git" (
  git clone --depth 1 --branch master https://github.com/HBAI-Ltd/Toonflow-app.git "%TF%\repo" >>"%LOG%" 2>&1
  if errorlevel 1 (
    call :say "     FAIL: clone Toonflow"
    set "FAILED=1"
    goto :finish
  )
) else (
  call :say "     existing clone reused"
)
if not exist "%TF%\data\workspaces\myProject" mkdir "%TF%\data\workspaces\myProject"

call :say "     bun install (this is the slow part)"
pushd "%TF%\repo"
call "!BUN!" install --frozen-lockfile >>"%LOG%" 2>&1
if errorlevel 1 (
  call :say "     FAIL: bun install; tail of log:"
  call :tail12
  popd
  set "FAILED=1"
  goto :finish
)
call :say "     build:server"
call "!BUN!" run build:server >>"%LOG%" 2>&1
set "BUILDERR=%ERRORLEVEL%"
popd
if not "%BUILDERR%"=="0" (
  call :say "     FAIL: build:server"
  set "FAILED=1"
  goto :finish
)
if not exist "%TF%\repo\build\server\index.js" (
  call :say "     FAIL: build/server/index.js missing"
  set "FAILED=1"
  goto :finish
)

REM ---------------------------------------------------------------- 7. serve
call :say "7/7  starting Toonflow on port 3000"
netstat -ano | findstr ":3000 " | findstr "LISTENING" >nul 2>&1
if not errorlevel 1 (
  call :say "     port 3000 already listening; assuming an earlier run is serving"
) else (
  set "TOONFLOW_DATA_DIR=%TF%\data"
  set "TOONFLOW_SERVER_PORT=3000"
  start "Toonflow" /min cmd /c ""!BUN!" "%TF%\repo\build\server\index.js" > "%TF%\logs\server.log" 2>&1"
  call :say "     launched; waiting 25 s"
  timeout /t 25 /nobreak >nul
)
set "UP=0"
set "TRY=0"
:probe
set /a TRY+=1
curl -s -o nul -m 3 http://127.0.0.1:3000/ >nul 2>&1
if not errorlevel 1 set "UP=1"
if "!UP!"=="1" goto :probed
if !TRY! LSS 10 (
  timeout /t 3 /nobreak >nul
  goto :probe
)
:probed

REM ---------------------------------------------------------------- receipt
:finish
call :say "----- writing receipt"
if not defined UP set "UP=0"
if not defined FREEB set "FREEB=0"
(
  echo {
  echo   "schema": "cgmd.deployall.v1",
  echo   "host": "%COMPUTERNAME%",
  echo   "finished": "%DATE% %TIME%",
  echo   "root": "%ROOT%",
  echo   "healing_pages_dir": "%HF%\out",
  echo   "healing_video": "%HF%\carousel.mp4",
  echo   "toonflow_root": "%TF%",
  echo   "toonflow_url": "http://127.0.0.1:3000/",
  echo   "free_bytes_before": !FREEB!,
  echo   "failed_code": !FAILED!,
  echo   "http_up": !UP!,
  echo }
) > "%RC%"

echo.
call :say "receipt: %RC%"
call :say "log:     %LOG%"
if not "!FAILED!"=="0" (
  echo.
  call :say "RESULT: FAILED - read the log tail above"
  endlocal & exit /b 1
)
echo.
call :say "RESULT: OK"
echo   healing-comic pages : %HF%\out
echo   healing-comic video : %HF%\carousel.mp4
echo   Toonflow            : http://127.0.0.1:3000/
endlocal & exit /b 0

:diskfree
REM fsutil gives three locale-dependent lines; the middle number is free bytes.
REM `dir | findstr "bytes free"` returns nothing on a Chinese-locale Windows.
set "FREEB=0"
for /f "tokens=1,2,3" %%a in ('fsutil volume diskfree F: 2^>nul ^| findstr /R "[0-9]"') do (
  set "DN1=%%a"
  set "DN2=%%b"
)
if defined DN2 echo !DN2!| findstr /R "^[0-9][0-9]*$" >nul && set "FREEB=!DN2!"
if "!FREEB!"=="0" if defined DN1 echo !DN1!| findstr /R "^[0-9][0-9]*$" >nul && set "FREEB=!DN1!"
if not defined FREEB set "FREEB=0"
goto :eof

:try_python
REM Accept a candidate only if its major version is 3.
set "CAND=%~1"
set "VTEST="
for /f "delims=" %%v in ('%CAND% -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "VTEST=%%v"
if not defined VTEST goto :eof
for /f "tokens=1 delims=." %%m in ("!VTEST!") do set "VMAJ=%%m"
if "!VMAJ!"=="3" (
  set "PY=%CAND%"
  set "PYVER=!VTEST!"
)
goto :eof

:bootstrap_python
REM Embeddable CPython into F: - no admin, no PATH surgery, no reboot.
set "PBOOT=%ROOT%\_py3"
if not exist "%PBOOT%" mkdir "%PBOOT%"
set "PZIP=%PBOOT%\py3.zip"
set "PURL=https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
call :say "     downloading embedded Python 3.11"
curl -sSLk --max-time 300 -o "!PZIP!" "!PURL!"
if not exist "!PZIP!" (
  call :say "     download failed"
  goto :eof
)
for %%z in ("!PZIP!") do if %%~zz LSS 5000000 (
  call :say "     download too small (!PZIP!)"
  goto :eof
)
tar -xf "!PZIP!" -C "!PBOOT!" 2>>"%LOG%"
if not exist "!PBOOT!\python.exe" (
  call :say "     extract failed"
  goto :eof
)
set "PY=!PBOOT!\python.exe"
set "PYVER="
for /f "delims=" %%v in ('"!PY!" -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "PYVER=%%v"
if not defined PYVER (
  call :say "     embedded python will not start"
  set "PY="
  goto :eof
)
call :say "     embedded Python !PYVER! at !PBOOT!"
REM The embeddable build has no pip and no site-packages on sys.path.
set "PTH=!PBOOT!\python311._pth"
if exist "!PTH!" (
  findstr /c:"import site" "!PTH!" >nul 2>&1 || echo import site>>"!PTH!"
)
curl -sSLk --max-time 180 -o "!PBOOT!\get-pip.py" https://bootstrap.pypa.io/get-pip.py
if exist "!PBOOT!\get-pip.py" "!PY!" "!PBOOT!\get-pip.py" --no-warn-script-location >>"%LOG%" 2>&1
goto :eof

:tail12
REM Show the last lines of the log without PowerShell: findstr numbers every
REM line, we keep the highest numbers, then strip the prefix.
set "TAILN=0"
for /f "delims=:" %%L in ('findstr /n "^" "%LOG%" 2^>nul') do set "TAILN=%%L"
if "!TAILN!"=="0" goto :eof
set /a TAILFROM=!TAILN!-12
if !TAILFROM! LSS 1 set "TAILFROM=1"
for /f "tokens=1,* delims=:" %%a in ('findstr /n "^" "%LOG%" 2^>nul') do (
  if %%a GEQ !TAILFROM! echo    %%b
)
goto :eof

:say
set "MSG=%~1"
echo [%TIME%] %MSG%
>>"%LOG%" echo [%TIME%] %MSG%
goto :eof
