$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Get-Python {
    $c = Get-Command python -ErrorAction SilentlyContinue
    if ($c -and ($c.Source -notlike "*WindowsApps*")) { return $c.Source }
    $c = Get-Command py -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
                     "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
                     "C:\Python311\python.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "未找到 Python，请确认已安装 Python 3.10+"
}

$python = Get-Python
& $python verify.py
exit $LASTEXITCODE
