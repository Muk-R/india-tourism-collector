[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $SessionBRoot,

    [Parameter(Mandatory = $true)]
    [string] $SessionCRoot,

    [string] $RepoRoot = (Split-Path -Parent $PSScriptRoot),

    [ValidateSet('complete', 'in_progress', 'resumable')]
    [string] $ExtractionStatus = 'complete'
)

$ErrorActionPreference = 'Stop'
$RepoRoot = [IO.Path]::GetFullPath($RepoRoot)
$SessionBRoot = [IO.Path]::GetFullPath($SessionBRoot)
$SessionCRoot = [IO.Path]::GetFullPath($SessionCRoot)

foreach ($path in @($RepoRoot, $SessionBRoot, $SessionCRoot)) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) {
        throw "Directory does not exist: $path"
    }
}

function Get-SessionFiles([string] $Root, [string[]] $Extensions) {
    Get-ChildItem -LiteralPath $Root -File -Recurse -ErrorAction SilentlyContinue |
        Where-Object {
            $Extensions -contains $_.Extension.ToLowerInvariant() -and
            $_.FullName -notmatch '[\\/](\.git|node_modules|\.venv|venv|\.wrangler)[\\/]'
        }
}

$dataExtensions = @('.pbf', '.sqlite', '.sqlite3', '.db', '.gpkg', '.csv', '.geojson', '.parquet', '.jsonl')
$dataFiles = @(
    (Get-SessionFiles $SessionBRoot $dataExtensions)
    (Get-SessionFiles $SessionCRoot $dataExtensions)
) | Sort-Object -Property FullName -Unique
$sessionCDatabases = @(Get-SessionFiles $SessionCRoot @('.sqlite', '.sqlite3', '.db'))
if ($dataFiles.Count -eq 0) { throw 'No supported source files found in the Session B/C roots.' }
if ($sessionCDatabases.Count -eq 0) { throw 'No Session C SQLite database found; refusing to register an empty enrichment checkpoint.' }

$datasets = @()
foreach ($file in $dataFiles) {
    Write-Host "Hashing existing file (no copy): $($file.FullName)"
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    $datasets += [ordered]@{
        path = $file.FullName
        sha256 = $hash
        source = if ($file.FullName.StartsWith($SessionBRoot, [StringComparison]::OrdinalIgnoreCase)) { 'session-b' } else { 'session-c' }
    }
}

$checkpointFiles = @(Get-ChildItem -LiteralPath $SessionCRoot -File -Recurse -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -match '(?i)checkpoint|manifest|handoff|resume' -and
        $_.Extension -in @('.json', '.jsonl', '.yaml', '.yml', '.csv', '.md') -and
        $_.FullName -notmatch '[\\/](\.git|node_modules|\.venv|venv|\.wrangler)[\\/]'
    } | Sort-Object -Property FullName -Unique)

$handoffIndexPath = Join-Path $RepoRoot 'data\pilot\session-c-handoff-index.json'
$handoffIndex = [ordered]@{
    session_c_root = $SessionCRoot
    databases = @($sessionCDatabases | ForEach-Object { $_.FullName })
    checkpoints = @($checkpointFiles | ForEach-Object {
        [ordered]@{
            path = $_.FullName
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
    instruction = 'Resume from these exact databases and checkpoint files. Do not re-extract, rebuild caches, or repeat completed batches.'
}

$manifestPath = Join-Path $RepoRoot 'data\pilot\manifest.json'
$manifest = [ordered]@{
    datasets = $datasets
    extraction = [ordered]@{
        status = $ExtractionStatus
        handoff = 'Existing Session B intake; this bootstrap does not run extraction.'
    }
    stages = [ordered]@{}
}

New-Item -ItemType Directory -Path (Split-Path -Parent $handoffIndexPath) -Force | Out-Null
$handoffJson = $handoffIndex | ConvertTo-Json -Depth 12
$handoffTemp = "$handoffIndexPath.tmp"
[IO.File]::WriteAllText($handoffTemp, $handoffJson + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $handoffTemp -Destination $handoffIndexPath -Force
$handoffHash = (Get-FileHash -LiteralPath $handoffIndexPath -Algorithm SHA256).Hash.ToLowerInvariant()

foreach ($taskId in @('attraction-enrichment', 'food-enrichment', 'accommodation-enrichment')) {
    $manifest.stages[$taskId] = [ordered]@{
        status = 'resumable'
        handoff_path = $handoffIndexPath
        sha256 = $handoffHash
    }
}

$manifestJson = $manifest | ConvertTo-Json -Depth 20
$manifestTemp = "$manifestPath.tmp"
[IO.File]::WriteAllText($manifestTemp, $manifestJson + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $manifestTemp -Destination $manifestPath -Force

$rootsFile = Join-Path $RepoRoot '.pilot\allowed-data-roots.json'
New-Item -ItemType Directory -Path (Split-Path -Parent $rootsFile) -Force | Out-Null
$rootsJson = [ordered]@{ roots = @($SessionBRoot, $SessionCRoot) } | ConvertTo-Json -Depth 4
$rootsTemp = "$rootsFile.tmp"
[IO.File]::WriteAllText($rootsTemp, $rootsJson + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $rootsTemp -Destination $rootsFile -Force

Write-Host 'Session data connected by absolute paths; no PBF, SQLite, or checkpoint files were copied.'
Write-Host "Local manifest: $manifestPath"
Write-Host "Session C checkpoint index: $handoffIndexPath"
Push-Location $RepoRoot
try {
    python scripts/pilot_coordinator.py dry-run --run-id windows-session-bridge
} finally {
    Pop-Location
}
