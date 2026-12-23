@echo off
rem Starts Home Lights without a console window.
where pyw >nul 2>nul && (start "" pyw "%~dp0app.py" %* & exit /b)
start "" pythonw "%~dp0app.py" %*
