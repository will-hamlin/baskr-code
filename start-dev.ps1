# start-dev.ps1 - one-shot local dev startup for baskr.
# Launches Postgres (the durable system of record - the backend REFUSES TO BOOT
# without it), Redis, the FastAPI backend (dev UI at /dev), and the Vite
# frontend, each in its own window where needed.
# Safe to re-run: services already listening on their ports are reused, not duplicated.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

function Test-Port([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect("127.0.0.1", $Port)
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Wait-Port([int]$Port, [int]$Tries = 40) {
    $n = 0
    while (-not (Test-Port $Port) -and $n -lt $Tries) {
        Start-Sleep -Milliseconds 250
        $n++
    }
    return (Test-Port $Port)
}

function Start-DevWindow([string]$Title, [string]$WorkDir, [string]$Command) {
    Start-Process powershell -ArgumentList @(
        "-NoExit",
        "-Command",
        "`$Host.UI.RawUI.WindowTitle = '$Title'; Set-Location '$WorkDir'; $Command"
    )
}

$hasDocker = [bool](Get-Command docker -ErrorAction SilentlyContinue)

# --- backend\.env (must exist before the Postgres check reads it) -------------
$envFile = "$root\backend\.env"
if (-not (Test-Path $envFile)) {
    Copy-Item "$root\backend\.env.example" $envFile
    Write-Host "Env:      created backend\.env from .env.example." -ForegroundColor Yellow
}

# --- Postgres - HARD REQUIREMENT (system of record; boot aborts without it) ---
# Resolution order: DATABASE_URL already set in backend\.env (e.g. Supabase or
# your own server) -> reuse it; otherwise start a local Docker Postgres on 5433
# (named volume, so your dev data survives restarts) and write DATABASE_URL.
$dbLine = Select-String -Path $envFile -Pattern '^\s*DATABASE_URL\s*=\s*\S' -ErrorAction SilentlyContinue
if ($dbLine) {
    $dsn = ($dbLine.Line -replace '^\s*DATABASE_URL\s*=\s*', '').Trim()
    if ($dsn -match '@(127\.0\.0\.1|localhost):(\d+)') {
        $pgPort = [int]$Matches[2]
        if (Test-Port $pgPort) {
            Write-Host "Postgres: DATABASE_URL points at local port $pgPort - already up, reusing it." -ForegroundColor Green
        } elseif ($hasDocker -and (docker ps -aq -f name='^baskr-postgres$')) {
            Write-Host "Postgres: starting existing baskr-postgres container."
            docker start baskr-postgres | Out-Null
            if (-not (Wait-Port $pgPort)) {
                Write-Host "Postgres: container started but port $pgPort not answering - check 'docker logs baskr-postgres'." -ForegroundColor Red
                exit 1
            }
        } elseif ($hasDocker -and $dsn -eq 'postgresql://postgres:baskr@127.0.0.1:5433/baskr') {
            docker run -d --name baskr-postgres -e POSTGRES_PASSWORD=baskr -e POSTGRES_DB=baskr -p 127.0.0.1:5433:5432 -v baskr-pgdata:/var/lib/postgresql/data postgres:16-alpine | Out-Null
            if ($LASTEXITCODE -or !(Wait-Port 5433)) { throw 'Local Postgres failed to start.' }
        } else {
            Write-Host "Postgres: DATABASE_URL points at local port $pgPort but nothing is listening." -ForegroundColor Red
            Write-Host "          Fix: start your local Postgres, or remove DATABASE_URL from backend\.env and re-run to use Docker."
            exit 1
        }
    } else {
        Write-Host "Postgres: using remote DATABASE_URL from backend\.env (e.g. Supabase)." -ForegroundColor Green
    }
} elseif ($hasDocker) {
    $exists = docker ps -aq -f name='^baskr-postgres$'
    if ($exists) {
        Write-Host "Postgres: starting existing baskr-postgres container (data volume preserved)."
        docker start baskr-postgres | Out-Null
    } else {
        Write-Host "Postgres: no DATABASE_URL in backend\.env - creating Docker Postgres on 5433 (volume baskr-pgdata)."
        docker run -d --name baskr-postgres -e POSTGRES_PASSWORD=baskr -e POSTGRES_DB=baskr `
            -p 127.0.0.1:5433:5432 -v baskr-pgdata:/var/lib/postgresql/data postgres:16-alpine | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Postgres: Docker failed (is Docker Desktop running?)." -ForegroundColor Red
            exit 1
        }
    }
    if (-not (Wait-Port 5433)) {
        Write-Host "Postgres: not answering on 5433 - check 'docker logs baskr-postgres'." -ForegroundColor Red
        exit 1
    }
    Add-Content $envFile "`n# Added by start-dev.ps1: local Docker Postgres (container baskr-postgres, volume baskr-pgdata)"
    Add-Content $envFile "DATABASE_URL=postgresql://postgres:baskr@127.0.0.1:5433/baskr"
    Add-Content $envFile "DATABASE_SSL=disable"
    Write-Host "Postgres: wrote DATABASE_URL to backend\.env." -ForegroundColor Yellow
} else {
    Write-Host "Postgres: no DATABASE_URL in backend\.env and no Docker to create one." -ForegroundColor Red
    Write-Host "          Fix: install Docker Desktop, or set DATABASE_URL (e.g. a Supabase URI) in backend\.env."
    exit 1
}

# --- Redis (port 6379) ---------------------------------------------------------
if (Test-Port 6379) {
    Write-Host "Redis:    already running on 6379 - reusing it." -ForegroundColor Green
} elseif ($hasDocker) {
    Write-Host "Redis:    starting Docker redis-stack (full mode, has RediSearch)."
    docker run -d --rm -p 127.0.0.1:6379:6379 --name baskr-redis redis/redis-stack-server:latest | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Redis:    Docker failed (is Docker Desktop running?)." -ForegroundColor Red
        Write-Host "          Fix: start Docker Desktop and rerun."
        exit 1
    }
} else {
    Write-Host "Redis:    not running and no way to start it." -ForegroundColor Red
    Write-Host "          Fix: install and start Docker Desktop."
    exit 1
}

if (-not (Wait-Port 6379)) {
    Write-Host "Redis:    still not answering on 6379 - check the Redis window." -ForegroundColor Red
    exit 1
}

# --- Backend + dev UI (port 8000) ----------------------------------------------
$python = "$root\backend\.venv\Scripts\python.exe"
if (!(Test-Path $python)) { throw 'Install the backend virtual environment as described in README.' }
& $python -c "import redis; redis.Redis(host='127.0.0.1', socket_timeout=3).execute_command('FT._LIST')"
if ($LASTEXITCODE) { throw 'Redis on port 6379 must support RediSearch. Stop that Redis instance and rerun with Docker Desktop running.' }
if (Test-Port 8000) {
    Write-Host "Backend:  already running on 8000 - reusing it." -ForegroundColor Green
} else {
    if (-not (Test-Path $python)) {
        Write-Host "Backend:  backend\.venv not found - do the one-time setup first (README 'Set up the backend')." -ForegroundColor Red
        exit 1
    }
    Write-Host "Backend:  starting uvicorn on 8000."
    Start-DevWindow "baskr backend" "$root\backend" "& '$python' -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
}

# --- Frontend (port 5173) -------------------------------------------------------
if (Test-Port 5173) {
    Write-Host "Frontend: already running on 5173 - reusing it." -ForegroundColor Green
} else {
    Write-Host "Frontend: starting Vite on 5173."
    $npmPrefix = ""
    if (-not (Test-Path "$root\frontend\user-platform\node_modules")) {
        Write-Host "Frontend: node_modules missing - the frontend window will run npm install first." -ForegroundColor Yellow
        $npmPrefix = "npm install; "
    }
    Start-DevWindow "baskr frontend" "$root\frontend\user-platform" "`$env:BACKEND_ORIGIN = 'http://127.0.0.1:8000'; ${npmPrefix}npm run dev"
}

Write-Host ""
Write-Host "baskr is starting:" -ForegroundColor Cyan
Write-Host "  API       http://127.0.0.1:8000        (bearer auth; AUTH_DISABLED=true in dev .env)"
Write-Host "  Dev UI    http://127.0.0.1:8000/dev"
Write-Host "  Frontend  http://127.0.0.1:5173"
Write-Host "Close the individual windows (or Ctrl+C in them) to stop each service."
Write-Host "Local Postgres data persists in the baskr-pgdata Docker volume; 'docker stop baskr-postgres' to stop it."
