# Requires Windows PowerShell 5+ or PowerShell 7+
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host ""
Write-Host "Spec2Manual Agent · bootstrap" -ForegroundColor Cyan
Write-Host "项目目录：$Root"

$venv = Join-Path $Root ".venv"
$python = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $python)) {
    $launcher = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $versions = & py -0p 2>$null
        if ($versions -match "3\.12") { $launcher = @("py", "-3.12") }
        elseif ($versions -match "3\.11") { $launcher = @("py", "-3.11") }
    }
    if (-not $launcher) {
        if (Get-Command python -ErrorAction SilentlyContinue) {
            $version = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
            if ($version -notin @("3.11", "3.12")) {
                throw "需要 Python 3.11 或 3.12，当前为 $version。请安装后重试。"
            }
            $launcher = @("python")
        } else {
            throw "未找到 Python。请安装 Python 3.11/3.12（勾选 Add to PATH），或直接下载发布版 zip。"
        }
    }
    Write-Host "创建虚拟环境 .venv ..." -ForegroundColor DarkGray
    $exe = $launcher[0]
    $exeArgs = @($launcher[1..($launcher.Length - 1)])
    & $exe @exeArgs -m venv $venv
}

Write-Host "安装依赖（首次约 1-2 分钟）..." -ForegroundColor DarkGray
& $python -m pip install --upgrade pip --quiet
& $python -m pip install -e ".[dev]" --quiet

$exe = Join-Path $venv "Scripts\spec2manual.exe"
$demoArgs = @("demo")
if ($env:SPEC2MANUAL_E2E -eq "1") { $demoArgs += "--headed" }

Write-Host ""
Write-Host "开始一键 Demo ..." -ForegroundColor Cyan
& $exe @demoArgs
$code = $LASTEXITCODE
if ($code -ne 0) {
    throw "Demo 运行失败，退出码 $code。查看 runs 下最近一次运行的 logs。"
}

Write-Host ""
Write-Host "完成。产物在：$Root\runs" -ForegroundColor Green
Write-Host "后续命令：" -ForegroundColor DarkGray
Write-Host "  $exe doctor"
Write-Host "  $exe demo --keep-data"
Write-Host "  $exe init"
