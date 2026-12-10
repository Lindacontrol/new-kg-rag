# 知线 · Grid Inspection Insight - local operations helper
#
# Usage (from the repository root):
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 start
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 stop
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 status
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 test
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 backup
#   powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 restore -BackupDir runtime\backups\<timestamp>
#
# Backups contain backend\.env and experiment records: keep them out of version
# control. Secrets are never printed.

param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'status', 'logs', 'test', 'backup', 'restore', 'migrate')]
    [string]$Command = 'status',
    [string]$BackupDir = ''
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root '.venv\Scripts\python.exe'
$RunDir = Join-Path $Root 'runtime\run'
$LogDir = Join-Path $Root 'runtime\logs'
New-Item -ItemType Directory -Force -Path $RunDir, $LogDir | Out-Null

# MySQL tools are often not on PATH on Windows; probe the usual install dirs.
function Resolve-MysqlTool([string]$Name) {
    $command = Get-Command "$Name.exe", $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    $candidates = @(
        'D:\MySQL\MySQL Server 8.0\bin',
        'C:\Program Files\MySQL\MySQL Server 8.0\bin',
        'C:\Program Files\MySQL\MySQL Server 8.4\bin'
    ) | ForEach-Object { Join-Path $_ "$Name.exe" }
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { return $candidate }
    }
    throw "$Name not found; install MySQL client tools or put them on PATH."
}

function Get-EnvValue([string]$Key) {
    $envFile = Join-Path $Root 'backend\.env'
    if (-not (Test-Path $envFile)) { return '' }
    foreach ($line in Get-Content $envFile) {
        if ($line -match "^\s*$([regex]::Escape($Key))\s*=\s*(.*)$") {
            return $Matches[1].Trim()
        }
    }
    return ''
}

function Show-ChildStatus([string]$Name) {
    $pidFile = Join-Path $RunDir "$Name.pid"
    if (-not (Test-Path $pidFile)) { return "${Name}: stopped" }
    $childPid = [int](Get-Content $pidFile)
    $process = Get-Process -Id $childPid -ErrorAction SilentlyContinue
    if ($process) { return "${Name}: running (pid $childPid)" }
    return "${Name}: stopped (stale pid file)"
}

function Start-Child([string]$Name, [string[]]$Arguments) {
    $pidFile = Join-Path $RunDir "$Name.pid"
    if ((Test-Path $pidFile) -and (Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue)) {
        Write-Host "${Name}: already running"
        return
    }
    $logFile = Join-Path $LogDir "$Name.log"
    $process = Start-Process -FilePath $Python -ArgumentList $Arguments `
        -WorkingDirectory $Root -RedirectStandardOutput $logFile `
        -RedirectStandardError "$logFile.err" -PassThru -WindowStyle Hidden
    Set-Content -Path $pidFile -Value $process.Id
    Write-Host "${Name}: started (pid $($process.Id)), log: $logFile"
}

function Stop-Child([string]$Name) {
    $pidFile = Join-Path $RunDir "$Name.pid"
    if (-not (Test-Path $pidFile)) { Write-Host "${Name}: not running"; return }
    $childPid = [int](Get-Content $pidFile)
    $process = Get-Process -Id $childPid -ErrorAction SilentlyContinue
    if ($process) {
        # Only kill the child tree we started, never an unrelated process.
        taskkill /PID $childPid /T /F | Out-Null
        Write-Host "${Name}: stopped (pid $childPid)"
    } else {
        Write-Host "${Name}: stale pid file removed"
    }
    Remove-Item $pidFile -Force
}

switch ($Command) {
    'start' {
        & $Python scripts\neo4j_dev.py start
        & $Python scripts\apply_migrations.py
        Start-Child 'backend' @('-m', 'uvicorn', 'app.web.app:app', '--app-dir', 'backend',
            '--host', '127.0.0.1', '--port', '8000')
        if (Test-Path (Join-Path $Root 'frontend\package.json')) {
            $npm = (Get-Command npm -ErrorAction SilentlyContinue)
            if ($npm) {
                $frontPid = Join-Path $RunDir 'frontend.pid'
                if (-not ((Test-Path $frontPid) -and (Get-Process -Id ([int](Get-Content $frontPid)) -ErrorAction SilentlyContinue))) {
                    $proc = Start-Process -FilePath 'npm.cmd' -ArgumentList 'run', 'dev' `
                        -WorkingDirectory (Join-Path $Root 'frontend') `
                        -RedirectStandardOutput (Join-Path $LogDir 'frontend.log') `
                        -RedirectStandardError (Join-Path $LogDir 'frontend.log.err') `
                        -PassThru -WindowStyle Hidden
                    Set-Content -Path $frontPid -Value $proc.Id
                    Write-Host "frontend: started (pid $($proc.Id))"
                }
            } else {
                Write-Host 'frontend: npm not found, skipped'
            }
        }
        Write-Host 'started: backend http://127.0.0.1:8000  frontend http://localhost:5173'
    }
    'stop' {
        Stop-Child 'frontend'
        Stop-Child 'backend'
        & $Python scripts\neo4j_dev.py stop
    }
    'status' {
        Show-ChildStatus 'backend'
        Show-ChildStatus 'frontend'
        & $Python scripts\neo4j_dev.py status
    }
    'logs' {
        Get-ChildItem $LogDir -File | ForEach-Object {
            Write-Host "==== $($_.Name) (last 40 lines) ===="
            Get-Content $_.FullName -Tail 40
        }
    }
    'test' {
        & $Python -m pytest backend\tests
    }
    'migrate' {
        & $Python scripts\apply_migrations.py
    }
    'backup' {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $target = Join-Path $Root "runtime\backups\$stamp"
        New-Item -ItemType Directory -Force -Path $target | Out-Null

        $dbName = Get-EnvValue 'MYSQL_DATABASE'
        $dbUser = Get-EnvValue 'MYSQL_USERNAME'
        if (-not $dbName) { $dbName = 'grid_insight' }
        if (-not $dbUser) { $dbUser = 'grid_insight' }
        $dumpFile = Join-Path $target 'mysql.sql'
        $dbPassword = Get-EnvValue 'MYSQL_PASSWORD'
        $previous = $env:MYSQL_PWD
        try {
            $env:MYSQL_PWD = $dbPassword
            # --no-tablespaces: the app account has no PROCESS privilege and does
            # not need it (it never dumps tablespace metadata).
            # Redirect through cmd so dump errors are not turned into terminating
            # PowerShell errors by the stderr stream.
            cmd /c "`"$(Resolve-MysqlTool 'mysqldump')`" --single-transaction --routines --triggers --no-tablespaces -h $(Get-EnvValue 'MYSQL_HOST') -P $(Get-EnvValue 'MYSQL_PORT') -u $dbUser $dbName > `"$dumpFile`""
            if ((-not (Test-Path $dumpFile)) -or (Get-Item $dumpFile).Length -eq 0) {
                throw "mysqldump produced no output: $dumpFile"
            }
        } finally {
            $env:MYSQL_PWD = $previous
        }
        Write-Host "mysql: dumped to $dumpFile"

        # Neo4j: copy the isolated instance's data directory while it is stopped.
        & $Python scripts\neo4j_dev.py stop | Out-Null
        $neo4jData = Join-Path $Root 'runtime\neo4j\data'
        if (Test-Path $neo4jData) {
            Copy-Item -Recurse -Force $neo4jData (Join-Path $target 'neo4j-data')
            Write-Host 'neo4j: data directory copied'
        }
        Copy-Item -Force (Join-Path $Root 'backend\.env') $target
        if (Test-Path (Join-Path $Root 'runtime\experiments')) {
            Copy-Item -Recurse -Force (Join-Path $Root 'runtime\experiments') $target
        }
        Copy-Item -Force (Join-Path $Root 'database\mysql\schema.sql') $target
        Set-Content -Path (Join-Path $target 'README.txt') -Value @'
Backup contents: mysql.sql (mysqldump), neo4j-data/, .env, experiments/, schema.sql.
Restore with: scripts\dev.ps1 restore -BackupDir runtime\backups\<timestamp>
Contains secrets (.env): do not commit or share.
'@
        Write-Host "backup complete: $target"
    }
    'restore' {
        if (-not $BackupDir) { throw 'restore requires -BackupDir runtime\backups\<timestamp>' }
        $source = Resolve-Path $BackupDir
        $dbName = Get-EnvValue 'MYSQL_DATABASE'
        $dbUser = Get-EnvValue 'MYSQL_USERNAME'
        if (-not $dbName) { $dbName = 'grid_insight' }
        if (-not $dbUser) { $dbUser = 'grid_insight' }

        & $Python scripts\neo4j_dev.py stop | Out-Null
        $neo4jData = Join-Path $Root 'runtime\neo4j\data'
        if (Test-Path (Join-Path $source 'neo4j-data')) {
            if (Test-Path $neo4jData) { Remove-Item -Recurse -Force $neo4jData }
            Copy-Item -Recurse -Force (Join-Path $source 'neo4j-data') $neo4jData
            Write-Host 'neo4j: data directory restored'
        }

        $dumpFile = Join-Path $source 'mysql.sql'
        if (Test-Path $dumpFile) {
            $dbPassword = Get-EnvValue 'MYSQL_PASSWORD'
            $previous = $env:MYSQL_PWD
            try {
                $env:MYSQL_PWD = $dbPassword
                Get-Content $dumpFile | & (Resolve-MysqlTool 'mysql') -h (Get-EnvValue 'MYSQL_HOST') `
                    -P (Get-EnvValue 'MYSQL_PORT') -u $dbUser $dbName
            } finally {
                $env:MYSQL_PWD = $previous
            }
            Write-Host 'mysql: restored'
        }

        if (Test-Path (Join-Path $source 'experiments')) {
            Copy-Item -Recurse -Force (Join-Path $source 'experiments') (Join-Path $Root 'runtime')
        }
        & $Python scripts\neo4j_dev.py start

        Write-Host 'Restore check (NFR-06): verify manually that'
        Write-Host '  - a manually edited value is still in effect;'
        Write-Host '  - a deleted fact did NOT come back.'
        Write-Host 'Automated check: .venv\Scripts\python.exe -m pytest backend\tests\test_release.py -k "pinned or tombstone"'
    }
}
