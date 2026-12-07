@echo off

:: wait for system to bootup
timeout /t 40

set "APP_DIR=c:\hm"

:: cleanup old app files
del /q "%APP_DIR%\*"
FOR /D %%p IN ("%APP_DIR%\*.*") DO rmdir "%%p" /s /q

:: start app
:: set HM_LOG_FILE=z:\share\logs\herominer.log
set HM_CONFIG_DIR=z:\app\config

"%~dp0\cli.exe" daemon start

:: "%~dp0\app.exe" --log-file "z:\herowars\logs\herominer.log" --data-dir "m:\data" --share-dir "m:\persist" daemon start

pause
