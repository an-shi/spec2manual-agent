# Build an all-in-one Windows release folder + zip.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Venv = Join-Path $Root ".venv-build"
$Python = Join-Path $Venv "Scripts\python.exe"
$Browsers = Join-Path $Root "build\ms-playwright"
$Dist = Join-Path $Root "dist"
$AppDir = Join-Path $Dist "Spec2Manual"

Write-Host "Spec2Manual Agent · build" -ForegroundColor Cyan
if (-not (Test-Path $Python)) {
    Write-Host "创建构建环境 .venv-build ..." -ForegroundColor DarkGray
    $launcher = @("py", "-3.12")
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) { $launcher = @("python") }
    $exe = $launcher[0]
    $exeArgs = @($launcher[1..($launcher.Length - 1)])
    & $exe @exeArgs -m venv $Venv
    & $Python -m pip install --upgrade pip --quiet
}
& $Python -m pip install -e ".[bundle]" --quiet

if (-not (Get-ChildItem $Browsers -Filter "chromium-*" -ErrorAction SilentlyContinue)) {
    Write-Host "下载 Playwright Chromium 到 $Browsers ..." -ForegroundColor DarkGray
    $env:PLAYWRIGHT_BROWSERS_PATH = $Browsers
    & $Python -m playwright install chromium
} else {
    Write-Host "复用已有 Chromium：$Browsers" -ForegroundColor DarkGray
}
$env:PLAYWRIGHT_BROWSERS_PATH = $Browsers

if (Test-Path (Join-Path $Root "build\pyinstaller")) {
    Remove-Item (Join-Path $Root "build\pyinstaller") -Recurse -Force
}
if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }

& $Python -m PyInstaller --clean --noconfirm --distpath $Dist --workpath (Join-Path $Root "build\pyinstaller") packaging/spec2manual.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }

Copy-Item "README.md" $AppDir
Copy-Item "LICENSE" $AppDir
Copy-Item "THIRD_PARTY_NOTICES.md" $AppDir
Copy-Item "packaging\start-demo.cmd" $AppDir
Copy-Item "docs" $AppDir -Recurse -Force

$Version = & $Python -c "import spec2manual; print(spec2manual.__version__)"
$ZipName = "spec2manual-agent-windows-x64-$Version.zip"
$Zip = Join-Path $Dist $ZipName
if (Test-Path $Zip) { Remove-Item $Zip -Force }
Compress-Archive -Path $AppDir -DestinationPath $Zip -CompressionLevel Optimal
$Hash = (Get-FileHash $Zip -Algorithm SHA256).Hash
"$Hash  $ZipName" | Out-File (Join-Path $Dist "$ZipName.sha256") -Encoding ascii

Write-Host ""
Write-Host "构建完成：" -ForegroundColor Green
Write-Host "  目录：$AppDir"
Write-Host "  压缩包：$Zip"
Write-Host "  SHA256：$Hash"
Write-Host "在干净 Windows 机器上运行：$AppDir\start-demo.cmd"
