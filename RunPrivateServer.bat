@echo off
set /p port=Enter server port: 
set "slots=200"
set /p "slots=Enter server max slots [1-255, default 200]: "
set /p name=Enter lobby name: 
set /p pwd=Enter lobby password: 
SokuLobbiesServer.exe "%port%" "%slots%" "%name%" "%pwd%"
pause
