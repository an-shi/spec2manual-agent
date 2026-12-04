# Convenience launcher for a local development checkout.
$Root = $PSScriptRoot
$Exe = Join-Path $Root ".venv\Scripts\spec2manual.exe"
if (-not (Test-Path $Exe)) {
    Write-Error "未找到 $Exe。请先运行 scripts\bootstrap.ps1 初始化环境。"
    exit 1
}
& $Exe desktop
exit $LASTEXITCODE
