# 桌面工作台

## UI 技术栈

桌面壳使用 **pywebview + WebView2**，界面由本地 HTML/CSS/JS 渲染。它提供接近 Electron 的视觉效果，但复用系统 WebView2，不额外打包 Chromium。Python 工作流通过 `js_api` 与页面通信；PySide6 / Tkinter 仅作为回退。

## 启动

```bash
spec2manual desktop
```

发布包中直接运行：

```text
Spec2Manual.exe
```

不传参数时默认打开桌面工作台；需要 Demo 时可运行 `start-demo.cmd` 或 `Spec2Manual.exe demo`。

## 页面

### 项目

- 左侧「项目」列表，点 `+` 选择项目文件夹；
- 项目名默认取文件夹名，点项目右侧铅笔可重命名（只影响工作台归档，不修改磁盘目录）；
- 项目文件夹会作为新建会话时的默认源码目录；
- 项目持久化在 `%APPDATA%\Spec2Manual\desktop_projects.json`（macOS/Linux 对应配置目录）。

### 会话

- 在选中项目下创建多个会话；
- 展示输入模式、状态、更新时间；
- 支持运行、编辑、打开运行目录、打开交付包、删除；
- 会话持久化在 `%APPDATA%\Spec2Manual\desktop_sessions.json`（macOS/Linux 对应配置目录）。

### 新建会话

项目由左侧当前选择决定，会话里只需要填写本次运行的名称和输入资源。支持任意组合：

- PRD 文件：`.md / .txt / .docx / .pdf`；
- 源码目录；
- 已运行系统网址；
- 桌面软件程序路径与参数；
- 启动命令、工作目录、健康检查路径；
- 操作路径 YAML、造数规则 YAML；
- 数据库 DSN、环境、是否允许写入。

Agent 自动选择 Web / 桌面 / 源码静态模式。

### 设置

- 连接名称；
- 协议：Chat / Responses / Anthropic / Gemini；
- Base URL；
- 主 API Key + 多个额外 Key（自动轮换）；
- 默认模型、模型列表、从上游获取；
- 兼容 JSON 模式、视觉能力、自定义请求头；
- 极小连通性测试（约 8 tokens）；
- 运行产物目录；
- 后台无头浏览器（默认开启）；
- 数据库 DSN、环境、写入开关；
- 数据库备份与测试环境安全提示。

未配置可用 AI 模型时，项目/会话页和新建会话页会显示黄色提醒，开始任务会被拒绝；不会静默产出“只有文档”的结果。

### 运行

- 任务在后台线程执行，不阻塞界面；
- Playwright 使用无头浏览器，不抢当前窗口焦点，用户可继续处理其他工作；
- 实时日志与阶段进度；
- 完成后自动生成交付 zip；
- 自动弹出原生“保存文件”窗口，选择保存位置；
- 取消保存时 zip 仍保留在运行目录，可稍后通过「保存交付包」或 `spec2manual package <run-id>` 获取。

## 后台浏览器说明

- 发布包内置 Chromium；开发环境优先复用系统 Edge/Chrome；
- 默认 `automation.headless: true`，浏览器在后台运行；
- 每个任务使用独立 Playwright browser context，不污染用户浏览器配置；
- 不需要浏览器可见窗口，也不影响用户在桌面其他应用继续工作；
- 桌面软件项目使用 Pillow 原生截屏/可选 PyAutoGUI，不启动浏览器。

如果调试需要显示浏览器，可在设置中关闭“后台无头浏览器”，或在 CLI 加 `--headed`。

## 数据库备份

桌面工作台将数据库备份视为静默后台步骤：

1. 任务开始前自动确认测试环境与 allowlist；
2. 自动创建整库备份并记录路径/SHA256；
3. 不弹出逐任务确认窗口；
4. 备份失败则任务失败，不会合成手册；
5. 任务结束静默恢复备份。

CLI 仍保留 `--confirm-test-db` 作为非桌面/自动化场景的显式安全开关。
