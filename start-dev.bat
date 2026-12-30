@echo off
setlocal EnableExtensions

set "PROJECT_DIR=%~dp0"
set "PYTHON_EXE=%PROJECT_DIR%.venv\Scripts\python.exe"
set "FRONTEND_DIR=%PROJECT_DIR%frontend"
set "BACKEND_URL=http://127.0.0.1:8001/api/health"
set "FRONTEND_URL=http://127.0.0.1:5173"

cd /d "%PROJECT_DIR%"
if errorlevel 1 (
    echo Could not open project directory: "%PROJECT_DIR%"
    goto :failed
)

if not exist "%PROJECT_DIR%.env" (
    echo Missing .env file. Copy .env.example to .env and configure POSTGRES_URI and API_TOKEN.
    goto :failed
)

if not exist "%PYTHON_EXE%" (
    echo Python environment not found: "%PYTHON_EXE%"
    echo Create .venv and install backend\requirements.txt first.
    goto :failed
)
"%PYTHON_EXE%" -c "import fastapi, uvicorn, asyncpg, playwright" >nul 2>&1
if errorlevel 1 (
    echo Backend dependencies are missing from .venv.
    echo Run: .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
    goto :failed
)

where node.exe >nul 2>&1
if errorlevel 1 (
    echo Node.js is missing or not on PATH. Install Node.js, then reopen this window.
    goto :failed
)
where npm.cmd >nul 2>&1
if errorlevel 1 (
    echo npm is missing or not on PATH. Install Node.js, then reopen this window.
    goto :failed
)
if not exist "%FRONTEND_DIR%\package.json" (
    echo Frontend package.json was not found in "%FRONTEND_DIR%".
    goto :failed
)

echo Checking PostgreSQL on localhost:5432...
powershell -NoProfile -Command "$c = New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',5432); exit 0 } catch { exit 1 } finally { $c.Dispose() }" >nul 2>&1
if errorlevel 1 (
    for /f "delims=" %%S in ('powershell -NoProfile -Command "$s=Get-Service -Name postgresql* -ErrorAction SilentlyContinue ^| Select-Object -First 1; if ($s) { $s.Name }"') do set "POSTGRES_SERVICE=%%S"
    if defined POSTGRES_SERVICE (
        echo Starting PostgreSQL service "%POSTGRES_SERVICE%"...
        net start "%POSTGRES_SERVICE%" >nul 2>&1
    ) else (
        echo No PostgreSQL service was found. Start PostgreSQL manually.
    )
    powershell -NoProfile -Command "$c = New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',5432); exit 0 } catch { exit 1 } finally { $c.Dispose() }" >nul 2>&1
    if errorlevel 1 (
        echo PostgreSQL is not accepting connections on localhost:5432.
        echo Check PostgreSQL service and POSTGRES_URI in .env.
        goto :failed
    )
) else (
    echo PostgreSQL is accepting connections.
)

echo Checking Redis-compatible service on localhost:6379...
powershell -NoProfile -Command "$c = New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',6379); exit 0 } catch { exit 1 } finally { $c.Dispose() }" >nul 2>&1
if errorlevel 1 (
    sc query Memurai >nul 2>&1
    if not errorlevel 1 (
        echo Starting Memurai service...
        net start Memurai >nul 2>&1
    ) else (
        echo Memurai service not found. Redis features may be unavailable until Redis or Memurai is started.
    )
    powershell -NoProfile -Command "$c = New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',6379); exit 0 } catch { exit 1 } finally { $c.Dispose() }" >nul 2>&1
    if not errorlevel 1 echo Redis-compatible service is ready.
) else (
    echo Redis-compatible service is already accepting connections.
)

echo Checking frontend dependencies...
if not exist "%FRONTEND_DIR%\node_modules\.bin\vite.cmd" (
    if not exist "%FRONTEND_DIR%\package-lock.json" (
        echo Frontend lockfile is missing; cannot install reproducibly.
        goto :failed
    )
    echo Installing frontend dependencies with npm ci. This may take a few minutes...
    pushd "%FRONTEND_DIR%"
    call npm ci
    set "NPM_EXIT=%ERRORLEVEL%"
    popd
    if not "%NPM_EXIT%"=="0" (
        echo npm ci failed with exit code %NPM_EXIT%.
        goto :failed
    )
)

echo Starting backend on http://127.0.0.1:8001...
call :backend_healthy
if errorlevel 1 (
    powershell -NoProfile -Command "$l=Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue; if ($l) { exit 0 } else { exit 1 }" >nul 2>&1
    if not errorlevel 1 (
        echo Port 8001 is already in use, but the backend is unhealthy or lacks Playwright subprocess support.
        echo Close the existing backend or conflicting process, then run start-dev.bat again.
        goto :failed
    )
    start "AI Application Backend" /D "%PROJECT_DIR%" cmd /k ""%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8001 --reload --reload-dir backend --loop backend.uvicorn_loop:playwright_loop_factory"
    for /L %%I in (1,1,30) do (
        call :backend_healthy
        if not errorlevel 1 goto :backend_ready
        timeout /t 1 /nobreak >nul
    )
    echo Backend did not become healthy within 30 seconds.
    echo Check the AI Application Backend terminal for startup errors.
    goto :failed
) else (
    echo Backend is already running and PostgreSQL health check passed.
)

:backend_ready
echo Starting frontend on http://127.0.0.1:5173...
curl.exe --fail --silent --max-time 3 "%FRONTEND_URL%" >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "$l=Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue; if ($l) { exit 0 } else { exit 1 }" >nul 2>&1
    if not errorlevel 1 (
        echo Port 5173 is already in use, but the frontend did not respond.
        echo Close the conflicting process and run start-dev.bat again.
        goto :failed
    )
    start "AI Application Frontend" /D "%FRONTEND_DIR%" cmd /k "npm run dev"
    for /L %%I in (1,1,30) do (
        curl.exe --fail --silent --max-time 2 "%FRONTEND_URL%" >nul 2>&1
        if not errorlevel 1 goto :frontend_ready
        timeout /t 1 /nobreak >nul
    )
    echo Frontend did not respond within 30 seconds.
    echo Check the AI Application Frontend terminal for startup errors.
    goto :failed
) else (
    echo Frontend is already responding.
)

:frontend_ready
start "" "%FRONTEND_URL%"
echo.
echo Application is ready.
echo Backend:  http://127.0.0.1:8001/docs
echo Frontend: %FRONTEND_URL%
echo Keep the backend and frontend terminals open.
goto :done

:backend_healthy
powershell -NoProfile -Command "try { $r=Invoke-RestMethod -Uri '%BACKEND_URL%' -TimeoutSec 3; if ($r.postgres -and $r.playwright_subprocess_ready) { exit 0 }; exit 1 } catch { exit 1 }" >nul 2>&1
exit /b %ERRORLEVEL%

:failed
echo.
echo Startup stopped. Fix the message above and run start-dev.bat again.
pause
exit /b 1

:done
endlocal
exit /b 0
