$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

function Get-Docker {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("D:\docker\resources\bin\docker.exe", "C:\Program Files\Docker\Docker\resources\bin\docker.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "未找到 docker.exe"
}

$docker = Get-Docker
$stamp = Get-Date -Format "yyyyMMdd-HHmm"
$logFile = Join-Path $PSScriptRoot "logs\verify-$stamp.log"
New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "logs") | Out-Null

function Write-Log($text) {
    Write-Host $text
    Add-Content -Path $logFile -Value $text -Encoding utf8
}

Write-Log "== S1 Compose 语法 =="
& $docker compose config -q
$s1 = $LASTEXITCODE
Write-Log $(if ($s1 -eq 0) { "[PASS] compose config" } else { "[FAIL] compose config" })

Write-Log "== 1 容器健康 =="
$services = @("mongo", "neo4j", "api", "backup")
$running = @(& $docker compose ps --services --status running)
$ok = 1
foreach ($s in $services) {
    if ($running -contains $s) { Write-Log "[PASS] $s running" }
    else { Write-Log "[FAIL] $s not running"; $ok = 0 }
}

& $docker compose exec -T api python src/verify.py --containers-ok $ok 2>&1 | ForEach-Object { Write-Log $_ }
$code = $LASTEXITCODE
Write-Log ""
Write-Log "验证结束，退出码 $code，日志：logs/verify-$stamp.log"
exit $code
