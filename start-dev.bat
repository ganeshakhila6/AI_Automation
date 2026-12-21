@echo off
setlocal

set "PROJECT_DIR=%~dp0"
set "REDIS_SERVER=%LOCALAPPDATA%\Microsoft\WinGet\Packages\taizod1024.redis-windows-fork_Microsoft.Winget.Source_8wekyb3d8bbwe\redis-server.exe"
set "REDIS_CLI=%LOCALAPPDATA%\Microsoft\WinGet\Packages\taizod1024.redis-windows-fork_Microsoft.Winget.Source_8wekyb3d8bbwe\redis-cli.exe"

cd /d "%PROJECT_DIR%"

echo Starting PostgreSQL...
sc query postgresql-x64-17 >nul 2>&1
if not errorlevel 1 (
    net start postgresql-x64-17 >nul 2>&1
)

echo Starting Redis...
if exist "%REDIS_SERVER%" (
    tasklist /FI "IMAGENAME eq redis-server.exe" | find /I "redis-server.exe" >nul
    if errorlevel 1 (
        start "Redis" cmd /k ""%REDIS_SERVER%" --bind 127.0.0.1 --port 6379 --protected-mode yes"
    )
) else (
    echo Redis executable not found at:
    echo %REDIS_SERVER%
)

echo Starting Ollama...
where ollama >nul 2>&1
if not errorlevel 1 (
    tasklist /FI "IMAGENAME eq ollama.exe" | find /I "ollama.exe" >nul
    if errorlevel 1 (
        start "Ollama" cmd /k "ollama serve"
    )
) else (
    echo Ollama is not in PATH. Install Ollama or add it to PATH.
)

echo Starting backend on http://127.0.0.1:8001...
curl.exe --fail --silent --max-time 3 http://127.0.0.1:8001/api/health >nul 2>&1
if errorlevel 1 (
    start "AI Application Backend" cmd /k "cd /d "%PROJECT_DIR%" && ".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8001"
) else (
    echo Backend is already running on port 8001.
)

echo Starting frontend on http://127.0.0.1:5173...
curl.exe --fail --silent --max-time 3 http://127.0.0.1:5173 >nul 2>&1
if errorlevel 1 (
    start "AI Application Frontend" cmd /k "cd /d "%PROJECT_DIR%frontend" && npm run dev"
) else (
    echo Frontend is already running on port 5173.
)

timeout /t 5 /nobreak >nul

if exist "%REDIS_CLI%" (
    "%REDIS_CLI%" -h 127.0.0.1 -p 6379 ping
)

curl.exe --fail --silent --show-error --max-time 10 http://127.0.0.1:8001/api/health
if errorlevel 1 echo Backend health check did not pass yet.

start "" "http://127.0.0.1:5173"

echo.
echo Services started. Keep the Redis, Ollama, backend, and frontend terminals open.
echo Backend:  http://127.0.0.1:8001/docs
echo Frontend: http://127.0.0.1:5173
endlocal
