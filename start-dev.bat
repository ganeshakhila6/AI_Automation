@echo off
setlocal

set "PROJECT_DIR=%~dp0"
set "PYTHON_EXE=%PROJECT_DIR%.venv\Scripts\python.exe"

cd /d "%PROJECT_DIR%"

if not exist "%PYTHON_EXE%" (
    echo Python environment not found. Create .venv and install backend\requirements.txt first.
    pause
    exit /b 1
)
"%PYTHON_EXE%" -c "import fastapi, uvicorn" >nul 2>&1
if errorlevel 1 (
    echo FastAPI or Uvicorn is missing. Install backend\requirements.txt in the selected Python environment.
    pause
    exit /b 1
)

echo Starting PostgreSQL service, if installed...
for /f "delims=" %%S in ('powershell -NoProfile -Command "$s=Get-Service -Name postgresql* -ErrorAction SilentlyContinue; $s[0].Name"') do set "POSTGRES_SERVICE=%%S"
if defined POSTGRES_SERVICE (
    net start "%POSTGRES_SERVICE%" >nul 2>&1
) else (
    echo No PostgreSQL Windows service was found. Start PostgreSQL manually.
)

echo Starting Windows-native Redis service...
powershell -NoProfile -Command "$c = New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',6379); exit 0 } catch { exit 1 } finally { $c.Dispose() }" >nul 2>&1
if errorlevel 1 (
    sc query Memurai >nul 2>&1
    if errorlevel 1 (
        echo Memurai service not found. Install Memurai Developer to provide local Redis.
    ) else (
        net start Memurai >nul 2>&1
        powershell -NoProfile -Command "$c = New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',6379); exit 0 } catch { exit 1 } finally { $c.Dispose() }" >nul 2>&1
        if errorlevel 1 (
            echo Could not start Memurai. Try running start-dev.bat as Administrator.
        ) else (
            echo Memurai is ready on localhost:6379.
        )
    )
) else (
    echo Redis-compatible service is already accepting connections on port 6379.
)

echo Starting Ollama, if installed...
where ollama >nul 2>&1
if not errorlevel 1 (
    tasklist /FI "IMAGENAME eq ollama.exe" | find /I "ollama.exe" >nul
    if errorlevel 1 start "Ollama" cmd /k ollama serve
) else (
    echo Ollama was not found on PATH. Start Ollama manually.
)

echo Starting backend on http://127.0.0.1:8001...
curl.exe --fail --silent --max-time 3 http://127.0.0.1:8001/api/health >nul 2>&1
if errorlevel 1 (
    start "AI Application Backend" /D "%PROJECT_DIR%" cmd /k ""%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8001"
) else (
    echo Backend is already running on port 8001.
)

echo Starting frontend on http://127.0.0.1:5173...
curl.exe --fail --silent --max-time 3 http://127.0.0.1:5173 >nul 2>&1
if errorlevel 1 (
    start "AI Application Frontend" cmd /k "cd /d ""%PROJECT_DIR%frontend"" && npm run dev"
) else (
    echo Frontend is already running on port 5173.
)

for /L %%I in (1,1,15) do (
    curl.exe --fail --silent --max-time 2 http://127.0.0.1:8001/api/health >nul 2>&1
    if not errorlevel 1 goto backend_ready
    ping -n 2 127.0.0.1 >nul
)
echo Backend health check did not pass within 30 seconds.
goto backend_checked

:backend_ready
curl.exe --fail --silent --show-error --max-time 10 http://127.0.0.1:8001/api/health

:backend_checked

start "" "http://127.0.0.1:5173"

echo.
echo Services started. Keep the Redis, Ollama, backend, and frontend terminals open.
echo Ensure PostgreSQL is running before using the app.
echo Backend:  http://127.0.0.1:8001/docs
echo Frontend: http://127.0.0.1:5173
endlocal
