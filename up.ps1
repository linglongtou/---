$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Get-Docker {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("D:\docker\resources\bin\docker.exe", "C:\Program Files\Docker\Docker\resources\bin\docker.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "未找到 docker.exe，请确认 Docker Desktop 已安装"
}

$docker = Get-Docker

& $docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker 引擎未运行，正在启动 Docker Desktop..."
    $desktop = @("D:\docker\Docker Desktop.exe", "C:\Program Files\Docker\Docker\Docker Desktop.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($desktop) { Start-Process $desktop }
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 3
        & $docker info *> $null
        if ($LASTEXITCODE -eq 0) { break }
    }
}
& $docker info *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Docker 引擎启动失败：请确认 WSL2 已安装并重启系统（wsl --install），然后重新运行 .\up.ps1"
}

& $docker compose up -d --wait
& $docker compose ps --format "table {{.Name}}\t{{.Status}}\t{{.Ports}}"

Write-Host ""
Write-Host "演示页:      http://localhost:8000"
Write-Host "Neo4j:       http://localhost:7474"
$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.PrefixOrigin -ne 'WellKnown' -and $_.IPAddress -notlike '127.*' } | Select-Object -First 1).IPAddress
if ($ip) { Write-Host "局域网访问:  http://${ip}:8000" }
