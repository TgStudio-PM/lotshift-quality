@echo off
setlocal
pushd "%~dp0" || exit /b 1
py -3 -c "import sys;sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
  py -3 app.py --port 0 --open %*
  goto finished
)
python -c "import sys;sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
  python app.py --port 0 --open %*
  goto finished
)
echo Lotshift requires Python 3.10 or newer. Install Python and start again.
pause
popd
exit /b 1
:finished
set "station_exit=%errorlevel%"
if not "%station_exit%"=="0" pause
popd
exit /b %station_exit%
