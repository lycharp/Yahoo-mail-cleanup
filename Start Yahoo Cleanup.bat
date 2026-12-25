@echo off
title Yahoo Mail Cleanup
cd /d "%~dp0"
if not exist "app\yahoo_cleanup.py" goto unzip
if exist "python\python.exe" goto bundled
where py >nul 2>nul && goto installed
echo.
echo  Python is missing. Download the ready-made YahooMailCleanup zip,
echo  or install Python from https://www.python.org/downloads/ and try again.
echo.
pause
exit /b 1
:unzip
echo.
echo  Please unzip the whole folder first: right-click the zip file,
echo  choose Extract All, then open the new folder and try again.
echo.
pause
exit /b 1
:bundled
"python\python.exe" -I "app\yahoo_cleanup.py"
goto done
:installed
py -3 -I "app\yahoo_cleanup.py"
:done
if errorlevel 1 pause
