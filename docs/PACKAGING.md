# Spec2Manual Agent · 发布打包

目标：用户下载一个 zip，解压后双击 `Spec2Manual.exe` 打开桌面工作台，或运行 `start-demo.cmd` 完成 Demo；无需 Python、Node、Playwright、数据库或外部截图工具。

## 1. 构建 Windows 发布包

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build.ps1
```

构建脚本执行：

1. 创建/复用 `.venv-build`；
2. 安装 `.[bundle]`（PyInstaller）；
3. 用 `PLAYWRIGHT_BROWSERS_PATH=<repo>\build\ms-playwright` 下载 Chromium；
4. 运行 `pyinstaller packaging/spec2manual.spec`；
5. 复制 README、LICENSE、docs、`start-demo.cmd`；
6. 生成 `dist/spec2manual-agent-windows-x64.zip`。

产物：

```text
dist/Spec2Manual/
├─ Spec2Manual.exe            # 双击默认打开桌面工作台
├─ start-demo.cmd
├─ _internal/
│  ├─ ms-playwright/              # 随包 Chromium，无需再下载
│  ├─ examples/demo-taskboard/    # 一键 Demo
│  └─ Python runtime + deps
├─ docs/
├─ README.md
└─ LICENSE
```

运行时：

- `paths.resource_path()` 以 `sys._MEIPASS` 为根定位 `examples/` 与文档；
- `browser._configure_bundled_browser()` 将 `PLAYWRIGHT_BROWSERS_PATH` 指向 `_MEIPASS/ms-playwright`；
- 若随包 Chromium 缺失，会按顺序回退系统 Edge/Chrome；仍无则提示用户安装浏览器。

## 2. 构建体积与优化

| 组成 | 约体积 |
| --- | --- |
| Python 运行时 + pywebview / pythonnet | 60–90 MB |
| Chromium（Playwright） | 150–220 MB |
| 示例与文档 | < 1 MB |
| 压缩后 zip | 150–260 MB（视压缩而定） |

建议：

- 不启用 UPX：Windows Defender 误报概率更低；
- 只打包 Chromium，不打包 Firefox/WebKit；
- 若要进一步减包，可移除随包 Chromium，强制使用系统 Edge，但会降低“一次下载”确定性；
- PyInstaller 使用 **onedir** 而非 onefile：Playwright Node 驱动和浏览器在 onefile 下解压慢且容易触发杀软扫描。

## 3. 校验发布包

在干净 Windows 沙箱（无 Python、无 Node）执行：

```powershell
Expand-Archive spec2manual-agent-windows-x64.zip -DestinationPath D:\s2m
cd D:\s2m\Spec2Manual
.\Spec2Manual.exe doctor
.\Spec2Manual.exe demo
```

验收：

1. 不弹出缺失 Python/Node 的错误；
2. `doctor` 显示浏览器可用（随包 msedge 或 chromium）；
3. Demo 生成四份交付物与 `assets/`；
4. 默认任务结束后目标进程退出、SQLite 快照恢复；
5. `Spec2Manual.exe tools list` 正常。

## 4. Linux / macOS

`spec2manual.spec` 与路径逻辑跨平台；差异在浏览器安装：

```bash
export PLAYWRIGHT_BROWSERS_PATH="$PWD/build/ms-playwright"
python -m playwright install chromium
pyinstaller --clean --noconfirm packaging/spec2manual.spec
```

Linux 需要系统 WebKit/GTK 依赖（Playwright Chromium 官方要求）；macOS 首次使用需授予屏幕录制权限（仅桌面截屏需要，浏览器截图不需要）。

## 5. 常见问题

| 现象 | 处理 |
| --- | --- |
| 启动后找不到 Demo | 检查 `_internal/examples/demo-taskboard/app.py` 是否存在 |
| Playwright 报 executable not found | 检查 `_internal/ms-playwright` 与 `PLAYWRIGHT_BROWSERS_PATH` |
| 控制台中文乱码 | 发布版已在 CLI 启动时 reconfigure UTF-8；旧版 Windows Terminal 建议使用 Windows 11 |
| 桌面窗口未出现 | 确认 `_internal/gui/web`、`webview` 与 pythonnet 运行时被打包；Windows 需安装 WebView2 Runtime（Win10/11 通常自带） |
| 杀毒软件拦截 | 使用 onedir、代码签名、避免 UPX；提交误报 |
| DOCX 导出失败 | 确认 `python-docx` 被 PyInstaller hook 收集（`docx` hidden import） |

## 6. 发布清单

- [ ] `ruff check src tests`
- [ ] `pytest -q`
- [ ] `SPEC2MANUAL_E2E=1 pytest tests/test_e2e_demo.py`
- [ ] Windows 干净沙箱运行 `doctor` + `demo`
- [ ] 检查 zip 不含 `.env`、`runs/`、测试数据库、API Key
- [ ] 更新版本号与 CHANGELOG
- [ ] 生成 SHA256 校验文件
