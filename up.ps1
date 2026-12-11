# 一键启动：模型 → 容器 → 空库后台建图与入库。首次启动约 3 分钟服务可用，数据在后台补齐。
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
# 大文件下载时关闭进度条，否则 Invoke-WebRequest 会慢一个数量级
$ProgressPreference = "SilentlyContinue"

function Get-Docker {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("D:\docker\resources\bin\docker.exe", "C:\Program Files\Docker\Docker\resources\bin\docker.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "未找到 docker.exe，请确认 Docker Desktop 已安装"
}

$docker = Get-Docker

# docker 会往 stderr 打 WARNING，Stop 模式会把它当终止错误，统一在这里降级
function Invoke-Step {
    param([scriptblock]$Block)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Block; return $LASTEXITCODE }
    finally { $ErrorActionPreference = $prev }
}

$code = Invoke-Step { & $docker info *> $null }
if ($code -ne 0) {
    Write-Host "Docker 引擎未运行，正在启动 Docker Desktop..."
    $desktop = @("D:\docker\Docker Desktop.exe", "C:\Program Files\Docker\Docker\Docker Desktop.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($desktop) { Start-Process $desktop }
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 3
        $code = Invoke-Step { & $docker info *> $null }
        if ($code -eq 0) { break }
    }
    if ($code -ne 0) { throw "Docker 引擎 3 分钟内未就绪，请手工启动 Docker Desktop 后重试" }
}

# 首次运行自动生成 .env，避免验收机需要手工复制这一步
if (-not (Test-Path .env)) {
    Copy-Item ".env.example" ".env"
    Write-Host "未发现 .env，已从 .env.example 生成（默认值可直接运行，端口 8001）"
}

$port = "8001"
if (Test-Path .env) {
    $line = Select-String -Path .env -Pattern '^HOST_API_PORT=(\d+)' | Select-Object -First 1
    if ($line) { $port = $line.Matches[0].Groups[1].Value }
}

# 1) 先准备向量模型：api 启动即加载，缺失会让健康检查一直失败
#    用系统自带 HTTP 客户端下载，不依赖本机 Python 与任何 pip 包
$modelDir = Join-Path $PSScriptRoot "models\Qwen3-Embedding-0.6B-ONNX"
$model = Join-Path $modelDir "onnx\model_int8.onnx"
if (-not (Test-Path $model)) {
    Write-Host "[1/3] 下载本地 0.6B 向量模型（int8，约 585 MB，来自 ModelScope）..."
    $api = "https://www.modelscope.cn/api/v1/models/onnx-community/Qwen3-Embedding-0.6B-ONNX/repo?Revision=master&FilePath="
    $files = @("config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "onnx/model_int8.onnx")
    foreach ($f in $files) {
        $dst = Join-Path $modelDir $f
        $dir = Split-Path $dst -Parent
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        if ((Test-Path $dst) -and (Get-Item $dst).Length -gt 0) { continue }
        Write-Host "  下载 $f ..."
        try {
            Invoke-WebRequest -Uri ($api + $f) -OutFile "$dst.part" -UseBasicParsing -TimeoutSec 1800
            Move-Item -LiteralPath "$dst.part" -Destination $dst -Force
        } catch {
            throw "模型文件 $f 下载失败：$($_.Exception.Message)。请检查网络后重新运行 up.ps1（已下载的文件会自动跳过）"
        }
        Write-Host ("  完成 {0}  {1:N1} MB" -f $f, ((Get-Item $dst).Length / 1MB))
    }
}

# 2) 起服务并等待健康，超时直接报错而不是无限挂起
Write-Host "[2/3] 启动容器并等待健康..."
$code = Invoke-Step { & $docker compose config -q }
if ($code -ne 0) { throw "compose config 校验失败（检查 .env 与 docker-compose.yml）" }
$code = Invoke-Step { & $docker compose up -d --wait --wait-timeout 300 }
if ($code -ne 0) { throw "compose up 失败：300 秒内未全部健康，请执行 docker compose logs api 排查" }

# 3) 空库时在容器内后台建图与入库：服务立刻可用，数据边跑边补，脚本不会卡住
Write-Host "[3/3] 检查知识库..."
$nodes = 0
try { $nodes = (Invoke-RestMethod "http://localhost:$port/health" -TimeoutSec 120).graph.nodes } catch { }
$chunks = 0
try { $chunks = (Invoke-RestMethod "http://localhost:$port/admin/kb/stats" -TimeoutSec 30).total_chunks } catch { }

$bootLog = Join-Path $PSScriptRoot "logs\bootstrap.log"

if ($nodes -eq 0) {
    Write-Host "图谱为空，后台建图（约 1-2 分钟，期间问答自动走向量链路）..."
    Invoke-Step { & $docker compose exec -d api sh -c 'python -m tools.build_graph >> /app/logs/bootstrap.log 2>&1' } | Out-Null
}

$ingesting = $false
if ($chunks -eq 0) {
    Write-Host "知识库为空，后台入库（最小集约 3,100 块，纯 CPU 约 5-10 分钟）..."
    Write-Host "期间页面可以直接提问，向量点数会持续增长。"
    Invoke-Step { & $docker compose exec -d -e EMBED_BATCH=16 -e EMBED_WORKERS=1 api sh -c 'python -m tools.bootstrap_ingest >> /app/logs/bootstrap.log 2>&1' } | Out-Null
    $ingesting = $true
    for ($i = 0; $i -lt 12; $i++) {
        Start-Sleep -Seconds 10
        try { $chunks = (Invoke-RestMethod "http://localhost:$port/admin/kb/stats" -TimeoutSec 30).total_chunks } catch { }
        Write-Host ("  入库进度: {0} 点" -f $chunks)
        if ($chunks -ge 3100) { $ingesting = $false; break }
    }
}

$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $docker compose ps --format "table {{.Name}}\t{{.Status}}"
$ErrorActionPreference = $prev
Write-Host ""
Write-Host "向量点:      $chunks"
Write-Host "演示页:      http://localhost:$port"
Write-Host "移动壳:      http://localhost:$port/app"
$ip = (Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.PrefixOrigin -ne 'WellKnown' -and $_.IPAddress -notlike '127.*' } |
    Select-Object -First 1).IPAddress
if ($ip) { Write-Host "局域网访问:  http://${ip}:$port" }
if ($ingesting) {
    Write-Host ""
    Write-Host "知识库仍在后台入库，可继续提问，进度看 http://localhost:$port/health 的 qdrant.points；"
    Write-Host "或执行 docker compose logs -f api 查看入库日志。"
}
if ((Test-Path $bootLog) -and (Select-String -Path $bootLog -Pattern "Traceback" -SimpleMatch -Quiet)) {
    Write-Host ""
    Write-Host "后台建图/入库出现异常，详见 logs\bootstrap.log"
}
