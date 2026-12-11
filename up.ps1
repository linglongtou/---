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

# docker CLI 会把进度和 WARNING 写到 stderr，在 ErrorActionPreference=Stop 下会被当成
# NativeCommandError 直接中断脚本，所以调用期间临时降级错误策略，只看退出码
function Invoke-Docker {
    param([string[]]$DockerArgs)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $docker @DockerArgs 2>&1 | ForEach-Object { Write-Host $_.ToString() }
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code
}

function Test-DockerEngine {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    & $docker info *> $null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code -eq 0
}

if (-not (Test-DockerEngine)) {
    Write-Host "Docker 引擎未运行，正在启动 Docker Desktop..."
    $desktop = @("D:\docker\Docker Desktop.exe", "C:\Program Files\Docker\Docker\Docker Desktop.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($desktop) { Start-Process $desktop }
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 3
        if (Test-DockerEngine) { break }
    }
}
if (-not (Test-DockerEngine)) {
    throw "Docker 引擎启动失败：请确认 WSL2 已安装并重启系统（wsl --install），然后重新运行 .\up.ps1"
}

$code = Invoke-Docker @("compose", "up", "-d", "--wait")
if ($code -ne 0) { throw "docker compose up 失败（退出码 $code），请看上方输出" }
$null = Invoke-Docker @("compose", "ps", "--format", "table {{.Name}}\t{{.Status}}\t{{.Ports}}")

Write-Host ""
Write-Host "演示页:      http://localhost:8000"
Write-Host "Neo4j:       http://localhost:7474"
$ip = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.PrefixOrigin -ne 'WellKnown' -and $_.IPAddress -notlike '127.*' } | Select-Object -First 1).IPAddress
if ($ip) { Write-Host "局域网访问:  http://${ip}:8000" }
