@echo off
set "PYW=C:\Users\Administrator\AppData\Local\Programs\Python\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
start "" /D "%~dp0" "%PYW%" "%~dp0start.pyw"
