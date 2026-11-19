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
    $desktop = @("D:\docker\Docker Desktop.exe", "C:\Program Files\Docker\Docker\Docker Desktop.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($desktop) { Start-Process $desktop }
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 3
        & $docker info *> $null
        if ($LASTEXITCODE -eq 0) { break }
    }
}

& $docker compose config -q
if ($LASTEXITCODE -ne 0) { throw "compose config 校验失败" }

& $docker compose up -d --wait
if ($LASTEXITCODE -ne 0) { throw "compose up 失败" }

$modelDir = Join-Path $PSScriptRoot "models\Qwen3-Embedding-0.6B-ONNX\onnx\model_int8.onnx"
if (-not (Test-Path $modelDir)) {
    Write-Host "首次运行需下载本地 0.6B 向量模型（Qwen3-Embedding-0.6B int8，约 596 MB）..."
    $py = Get-Command python -ErrorAction SilentlyContinue
    if ($py) {
        & $py.Source (Join-Path $PSScriptRoot "tools\download_model.py")
    } else {
        & "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe" (Join-Path $PSScriptRoot "tools\download_model.py")
    }
    if ($LASTEXITCODE -ne 0) { throw "向量模型下载失败，请检查 ModelScope 网络" }
}

$port = "8000"
if (Test-Path .env) {
    $line = Select-String -Path .env -Pattern '^HOST_API_PORT=(\d+)' | Select-Object -First 1
    if ($line) { $port = $line.Matches[0].Groups[1].Value }
}

Write-Host "等待 API 与向量模型就绪..."
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 3
    try {
        $health = Invoke-RestMethod "http://localhost:$port/health" -TimeoutSec 5
        if ($health.embedding.ok) { break }
    } catch { }
}

& $docker compose ps --format "table {{.Name}}\t{{.Status}}"
Write-Host ""
Write-Host "演示页:      http://localhost:$port"
$ip = (Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.PrefixOrigin -ne 'WellKnown' -and $_.IPAddress -notlike '127.*' } |
    Select-Object -First 1).IPAddress
if ($ip) { Write-Host "局域网访问:  http://${ip}:$port" }
