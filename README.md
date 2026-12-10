# spec2manual-agent

> **一次下载，开箱即用。** 输入 PRD + 目标项目源码，自动完成「需求对齐 → 启动环境 → 仿真造数 → 浏览器操作 → 截图标注 → 双手册导出」的本地 Agent。

`spec2manual-agent` 面向需要交付软件操作手册、验收证据和培训材料的团队。它不是只会写文档的聊天机器人：它会真实启动目标系统、操作页面、截图、调用数据库校验，并把每一步产出可复核的证据链。

![登录页自动标注截图](docs/images/demo-login.png)

## 核心能力

- **一体化主程序**：CLI + WebView2 桌面工作台；会话、设置、任务运行、后台浏览器、交付包保存全部内置。
- **云端 + 本地模型双模式**：OpenAI 兼容 API、DeepSeek、Qwen、Moonshot，以及 Ollama / LM Studio / vLLM；按 `planning / extraction / writing / vision` 阶段分别路由模型。
- **原生数据库工具**：连接测试库、读取 DDL/元数据、按业务规则生成测试数据、只读状态校验、SQLite 快照/主键日志回滚。没有任意 SQL 写入口。
- **内置截图标注**：Pillow 原生实现框选、箭头、连线、文字、步骤徽章、高亮、马赛克，完全内置，无外部截图工具依赖。
- **真实浏览器执行**：Playwright 驱动，默认无头后台运行，不抢当前窗口焦点；优先复用系统 Edge/Chrome，缺失时可自动下载 Chromium。单步重试、超时、可选人工接管。
- **防上下文爆炸**：源码先构建轻量索引（路由树 + 接口摘要 + 实体 + DDL），按需检索代码片段，不把整个仓库塞进 Prompt。
- **断点续跑**：`state.json` 阶段级检查点；`resume` 可只重跑 `compose` 或从某一阶段继续。
- **双格式交付**：Markdown + 排版精美的 DOCX；用户手册重操作与 FAQ，培训手册重业务背景、角色协同与演练。
- **自带走查 Demo**：内置微型「云舟任务台」、SQLite 表、PRD、造数规则、操作路径，`spec2manual demo` 一键跑通；**不需要 API Key、外部数据库或 Node.js**。

## 桌面工作台

桌面壳使用 **pywebview + 本地 HTML/CSS/JS**，由系统 WebView2 渲染。视觉上接近 Electron，但不需要随包再带一份 Chromium；PySide6 与 Tkinter 仅作为回退。

运行 `Spec2Manual.exe`（无参数）或：

```bash
spec2manual desktop
```

桌面端包含：

- **项目驱动**：先在左侧选择项目文件夹，再在项目下创建多个会话；
- **会话页**：查看当前项目的会话状态、打开运行目录/交付包；
- **对话式新建会话**：发送一句需求说明，Agent 自动检查工作区并决定开始或提问；对话页显示思考耗时、运行过程、暂停/继续和模型返回的 reasoning 摘要；
- **全程对话**：网址、启动命令、桌面程序、数据库等信息直接在对话中补充；
- **设置页**：Chat/Responses/Anthropic/Gemini 协议、多个 API Key、模型列表、从上游获取、极小连通性测试、运行目录、后台浏览器、数据库 DSN 与静默备份；
- **运行页**：后台线程执行，实时日志与进度；无头浏览器不抢焦点，用户可继续处理其他工作；
- **自动交付**：任务完成后自动打包 `zip`，并弹出原生文件保存窗口；取消保存时 zip 仍保留在运行目录。

桌面任务完全自动处理，数据库备份静默执行，不逐任务打断用户。

## 三种输入方式

Agent 会按现有资源自动选择处理路径：

| 输入 | 行为 |
| --- | --- |
| **PRD + 系统网址** | 不要求源码；按 URL 连接已运行系统，执行浏览器操作、截图与手册合成 |
| **PRD + 源码目录** | 解析 PRD 并索引源码；可自动启动项目（配置 `target.start_command`）后执行 |
| **仅源码目录** | 从路由、页面、实体、DDL 自动推断功能点；没有运行入口时生成**源码静态手册**，不伪造截图 |

```powershell
# PRD + 已运行网址
spec2manual run --prd docs\PRD.md --url http://127.0.0.1:8000 --yes

# PRD + 源码
spec2manual run --prd docs\PRD.md --source . --config spec2manual.yaml

# 仅源码（无 PRD、无运行入口）
spec2manual run --source . --offline

# PRD + 桌面软件程序（基础桌面截屏模式）
spec2manual run --prd docs\PRD.md --program "C:\Program Files\MyApp\MyApp.exe" --program-arg "--demo"
```

PRD 支持 **Markdown / TXT / DOCX / 文本型 PDF**；PDF 使用 `pypdf` 提取，扫描件会给出 OCR 提示。源码模式没有截图时会明确提示，不会把静态分析伪装成真实操作。

## Demo

### 开发态一键运行（Windows）

```powershell
git clone <your-repo-url> spec2manual-agent
cd spec2manual-agent
powershell -ExecutionPolicy Bypass -File scripts/bootstrap.ps1

# 已初始化过环境后，可直接启动桌面工作台
.\start-desktop.cmd
# 或：.\start-desktop.ps1
```

如果希望在当前 PowerShell 里直接使用 `spec2manual` 命令：

```powershell
.\.venv\Scripts\Activate.ps1
spec2manual desktop
```

未激活虚拟环境时，也可以直接调用：

```powershell
.\.venv\Scripts\spec2manual.exe desktop
```


`bootstrap.ps1` 会：

1. 查找 Python 3.11/3.12；
2. 创建 `.venv` 并安装本仓库；
3. 运行 `spec2manual demo`；
4. 首次按需复用系统 Edge，或自动下载 Playwright Chromium。

手动执行等价于：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\spec2manual.exe demo
```

Linux / macOS：

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
spec2manual demo
```

### 发布态一次下载

发布产物是一个 **PyInstaller onedir 压缩包**，内含 Python、依赖、模板、Demo 与 Chromium。用户只需：

```text
解压 → 双击 start-demo.cmd 或运行 Spec2Manual.exe demo
```

构建方法见 [docs/PACKAGING.md](docs/PACKAGING.md)。开发态仍需要 Python；发布态不需要用户安装 Python、Node、Playwright 或数据库。

### Demo 做了什么

```
复制内置项目 → 启动云舟任务台（随机端口）
      → SQLite 建表 → 按 seed_rules.yaml 造数（用户/项目/任务）
      → Playwright 登录、建任务、检索、标记完成
      → 每步自动框选 + 步骤编号 + 文字标签，导出 PNG
      → 只读 SQL 校验 status=done / completed_at
      → 生成用户操作手册 + 培训手册（.md + .docx）
      → 停止服务 + 恢复 SQLite 快照（默认）
```

产物结构：

```text
runs/demo-YYYYMMDD-HHMMSS/
├─ state.json                 # 阶段检查点
├─ artifacts/                 # PRD、源码索引、对齐矩阵、造数会话、数据库结构、backup.json、sql_audit.jsonl
├─ backups/                   # 任务开始前整库备份 + manifest/SHA256
├─ evidence/                  # 每步截图 + execution.json
├─ output/
│  ├─ 用户操作手册.md / .docx
│  ├─ 培训手册.md / .docx
│  ├─ assets/                # 手册引用的标注截图
│  ├─ manifest.json
│  └─ 交付说明.md
└─ logs/                      # 目标应用日志 + 运行日志 + JSONL 事件
```

常用参数：

```powershell
spec2manual demo --runs-dir D:\deliverables        # 指定产物根目录
spec2manual demo --keep-data                       # 保留造数数据（不恢复快照）
spec2manual demo --keep-running                    # 保留目标服务，方便人工检查
spec2manual demo --headed                          # 显示浏览器窗口
spec2manual desktop                                # 打开桌面工作台
spec2manual package <run-id>                       # 仅打包交付物
```

Demo 使用离线启发式内容合成；真实项目配置模型后，规划与手册文案由 LLM 生成，离线模式仍可作为兜底。

## 架构总览

```text
┌────────────────────────── CLI / MCP stdio ──────────────────────────┐
│  init · doctor · run · resume · status · clean · demo · tools · mcp  │
└────────────────────────────────┬────────────────────────────────────┘
                                 │
┌────────────────────────────────▼────────────────────────────────────┐
│                    Workflow Engine（state.json 检查点）               │
│ align → environment → execute → compose → cleanup                    │
└──────┬───────────────┬──────────────────┬──────────────────┬─────────┘
       │               │                  │                  │
┌──────▼──────┐ ┌──────▼───────┐ ┌────────▼────────┐ ┌───────▼────────┐
│ PRD/源码索引 │ │ 进程 + DB工具 │ │ Playwright 执行器 │ │ 手册合成/导出   │
│ 路由/实体/DDL│ │ 沙箱/造数/回滚│ │ 截图 + 标注       │ │ MD + DOCX      │
└──────┬──────┘ └──────┬───────┘ └────────┬────────┘ └───────┬────────┘
       └───────────────┴──────────────────┴──────────────────┘
                                 │
        ┌────────────────────────▼─────────────────────────┐
        │ 统一基础设施：LlmService / ToolRegistry / Config  │
        │ 云端或本地模型 · 阶段路由 · 结构化输出修复 · 脱敏  │
        └──────────────────────────────────────────────────┘
```

### 模块边界

| 模块 | 职责 | 关键文件 |
| --- | --- | --- |
| `config.py` | 多层配置、路径解析、API Key 环境变量、阶段路由 | `src/spec2manual/config.py` |
| `llm/` | Provider 抽象、OpenAI 兼容实现、JSON 修复/重试、上下文裁剪 | `llm/router.py`, `llm/structured.py` |
| `scanner/` | PRD 解析、路由/页面/实体/DDL 索引、按需代码片段 | `scanner/indexer.py`, `scanner/prd.py` |
| `tools/db/` | 数据库沙箱、DDL 内省、造数引擎、只读校验、快照/日志回滚 | `tools/db/engine.py` |
| `tools/screenshot/` | 原生 Pillow 截图抓取与矩形/箭头/序号/文字标注 | `tools/screenshot/` |
| `automation/` | Playwright 生命周期、动作执行、重试、证据采集、自动标注 | `automation/browser.py` |
| `workflow/` | 阶段编排、状态持久化、对齐、规划、续跑、清理 | `workflow/engine.py`, `workflow/stages/` |
| `compose/` | 双手册内容模型、Markdown/DOCX 渲染、资产复制 | `compose/manuals.py`, `compose/exporter.py` |
| `demo/` + `examples/` | 零依赖 Demo 应用、PRD、造数规则、操作路径 | `examples/demo-taskboard/` |
| `mcp_server.py` | 将内置工具暴露为最小 MCP stdio Server | `src/spec2manual/mcp_server.py` |

详细设计见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 真实项目接入

### 1. 配置模型

交互式：

```bash
spec2manual init
```

非交互式：

```bash
# 云端 OpenAI 兼容
spec2manual init --provider cloud \
  --base-url https://api.deepseek.com/v1 \
  --model deepseek-chat \
  --api-key sk-xxx --no-vision

# 本机 Ollama
spec2manual init --provider ollama --model qwen2.5:7b

# 本机 LM Studio
spec2manual init --provider lmstudio \
  --base-url http://127.0.0.1:1234/v1 --model local-model
```

API Key 默认写进用户目录的 `.env`，不会写入 YAML 快照。也可以直接使用 `SPEC2MANUAL_API_KEY` 环境变量。

### 2. 写项目配置

复制 [config/spec2manual.example.yaml](config/spec2manual.example.yaml) 到项目根目录为 `spec2manual.yaml`，至少填写：

```yaml
project:
  name: 我的业务系统
  prd: docs/PRD.md
  source_dir: .
  operation_path: ""          # 可选；留空由 LLM/规则规划
  seed_plan: tests/seed_rules.yaml

target:
  start_command: "{python} manage.py runserver --noreload 127.0.0.1:{port}"
  cwd: "."
  base_url: "http://127.0.0.1:{port}"
  health_path: "/health/"
  startup_timeout_s: 60

database:
  enabled: true
  dsn: "sqlite:///data/test_app.db"
  environment: test            # 仅允许 test/testing/qa/ci
  allow_writes: true           # 显式二次开关
  allowed_sqlite_roots: ["."]
  seed_plan: tests/seed_rules.yaml
  snapshot_mode: auto
  cleanup_on_finish: true
```

### 3. 运行

```bash
spec2manual doctor
spec2manual run
# 或
spec2manual run --prd docs/PRD.md --source . --headed
```

第一次没有 `operation_path.yaml` 时：

1. LLM 结合 PRD、源码路由、代码片段生成可执行路径；
2. 若模型不可用，退化生成「页面可达性巡检」路径，并明确标记需人工复核；
3. 建议首次运行后检查 `artifacts/operation_path.generated.yaml`，把路径固化为项目内的 `operation_path.yaml`，后续结果更稳定。

### 4. 断点续跑与清理

```bash
spec2manual status <run-id>
spec2manual resume <run-id> --from-stage compose --force   # 只重做手册
spec2manual resume <run-id> --from-stage environment       # 重新启动+造数+执行
spec2manual restore <run-id>                               # 一键恢复任务前整库备份
spec2manual clean <run-id>                                 # 停服务 + 恢复整库备份（或按会话清理）
```

## 模型路由与降级

`spec2manual.yaml` 可以按阶段选择不同模型：

```yaml
llm:
  default_provider: cloud
  offline_mode: false
  providers:
    cloud:
      type: cloud
      base_url: https://api.deepseek.com/v1
      model: deepseek-chat
      api_key_env: SPEC2MANUAL_API_KEY
      supports_vision: false
    local:
      type: ollama
      base_url: http://127.0.0.1:11434/v1
      model: qwen2.5:7b
      supports_vision: false
    vision:
      type: cloud
      base_url: https://api.openai.com/v1
      model: gpt-4o-mini
      supports_vision: true
  stages:
    planning: cloud       # 操作路径规划
    extraction: local     # 结构化提取
    writing: cloud        # 手册文案
    vision: vision        # 视觉读图
```

- 本地模型结构化输出失败时，会做代码围栏剥离、前后文本提取、尾逗号修复、Python 字面量安全转换，并按配置自动重试；仍失败则回退规则结果。
- 视觉阶段模型不支持图片时，会给出明确警告并降级为 DOM 文本分析，不会中断整个任务。
- 所有 Prompt 都会经过字符预算裁剪；源码只给索引与按需片段。
- 桌面「设置」支持 **Chat / Responses / Anthropic / Gemini** 四种协议、Base URL、多个 API Key 自动轮换、模型列表与从上游获取、兼容 JSON 模式、自定义请求头；
- 「测试连接」只发送极小请求（约 8 tokens），不会消耗正常任务预算；
- **未配置可用 AI 时不会启动新会话**；CLI `run` 也会直接报错，只有显式 `--offline` 或 Demo 才允许离线生成。
- 详细配置见 [docs/CONFIG.md](docs/CONFIG.md)。

## 数据库安全沙箱

写入必须同时满足：

1. `database.environment` ∈ `{test, testing, qa, ci}`；
2. `database.allow_writes: true`；
3. SQLite 文件位于 `allowed_sqlite_roots` 内，且路径不含 `prod/production/live`；
4. 网络数据库（PostgreSQL/MySQL/Oracle/SQL Server/MongoDB/Redis）主机与库名命中 `allowed_hosts` / `allowed_databases` 白名单。

### 任务开始前：确认 + 强制整库备份

只要配置了数据库操作：

1. CLI 先展示脱敏 DSN，要求明确确认目标为**开发/测试库**；非交互环境必须传 `--confirm-test-db`，生产/不确定时拒绝启动。
2. 目标系统健康检查通过后、任何内省/造数之前，强制创建**整库备份**；备份失败立即中止，不会进入手册合成。
3. 控制台、运行摘要和 `artifacts/backup.json` 明确给出备份文件路径、格式、大小与 SHA256。
4. 任务结束自动恢复整库备份；也可以手动一键恢复：
   `spec2manual restore <run-id>` 或 `spec2manual clean <run-id>`。

备份格式：SQLite 文件级快照；PostgreSQL `pg_dump`；MySQL/MariaDB `mysqldump`；无原生工具时回退整库逻辑 JSON 备份；MongoDB/Redis 使用驱动导出。恢复前校验 SHA256 和 DSN 一致性。

造数使用 SQLAlchemy 参数化 INSERT，按外键拓扑顺序生成；记录主键日志，便于按主键清理。执行所有只读校验 SQL 前先经过 `SqlGuard` 审查，并写入 `artifacts/sql_audit.jsonl` 审计文件。

SQL 风险拦截：

- 校验工具只允许单条 `SELECT` / `WITH`；
- 禁止 `DROP` / `TRUNCATE` / `ALTER` / DML-CTE / 多条语句 / 注释绕过 / 锁定读 / `SELECT INTO`；
- 写路径不提供任意 SQL 执行入口；
- 清理采用 SQLAlchemy 主键条件删除，并强制 `WHERE` 条件；
- 备份/恢复/造数/校验均写 SQL 审计记录。

详见 [docs/TOOLS.md](docs/TOOLS.md)。

## 截图与标注

所有截图与标注都由内置 Pillow 实现，不需要安装任何外部截图应用：

- 浏览器截图：Playwright；
- 桌面截图：Pillow `ImageGrab`；
- 标注：矩形、椭圆、箭头、连线、画笔、文字、高亮、马赛克、步骤序号；
- 自动标注：定位控件 bounding box 后绘制红框、编号徽章和文字标签；
- 输出：PNG，截图文件名与步骤一一对应。

## 内置工具与 MCP

```bash
spec2manual tools list
spec2manual tools call db_introspect_schema --args '{"include_row_counts": true}'
spec2manual tools call image_annotate --args @args.json
spec2manual mcp
```

MCP stdio 工具包括：

- `db_test_connection`
- `db_backup`
- `db_restore_backup`
- `db_introspect_schema`
- `db_suggest_seed_plan`
- `db_seed_test_data`
- `db_validate`
- `db_cleanup`
- `db_list_seed_sessions`
- `screen_capture_annotated`
- `image_annotate`

数据库备份/恢复也作为 MCP 工具提供：`db_backup`、`db_restore_backup`。

Claude Desktop 配置：

```json
{
  "mcpServers": {
    "spec2manual": {
      "command": "spec2manual",
      "args": ["mcp"]
    }
  }
}
```

工具 Schema 与安全边界见 [docs/TOOLS.md](docs/TOOLS.md)。

## 目录结构

```text
spec2manual-agent/
├─ src/spec2manual/
│  ├─ cli.py · config.py · demo.py · env_manager.py · mcp_server.py · bundle.py
│  ├─ gui/                    # WebView2 桌面工作台（HTML/CSS/JS + Python 桥）
│  ├─ llm/                    # 双模式 Provider、阶段路由、结构化修复
│  ├─ scanner/                # PRD + 源码索引
│  ├─ tools/db/               # 沙箱、造数、校验、回滚
│  ├─ tools/screenshot/       # Pillow 原生截图与标注渲染
│  ├─ automation/             # Playwright 执行器
│  ├─ workflow/               # 引擎、检查点、四阶段
│  └─ compose/                # 双手册合成、MD/DOCX 导出
├─ examples/demo-taskboard/   # 零依赖 Demo 应用 + PRD + 造数规则 + 操作路径
├─ config/spec2manual.example.yaml
├─ scripts/                   # bootstrap / build
├─ packaging/                 # PyInstaller 入口与 spec
├─ docs/                      # 架构、配置、工具、桌面工作台、打包
├─ tests/                     # 71 个离线测试 + 可选浏览器 E2E
└─ pyproject.toml
```

## 测试

```bash
pytest -q
ruff check src tests
# 可选：真实浏览器 E2E（会启动 Demo、下载/复用浏览器）
$env:SPEC2MANUAL_E2E=1; pytest tests/test_e2e_demo.py -q
```

## 文档索引

- [docs/DESKTOP.md](docs/DESKTOP.md)：桌面工作台、会话、后台浏览器、自动交付
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：模块边界、状态机、失败语义
- [docs/CONFIG.md](docs/CONFIG.md)：完整配置与操作路径
- [docs/TOOLS.md](docs/TOOLS.md)：数据库/截图工具、备份恢复、MCP
- [docs/PACKAGING.md](docs/PACKAGING.md)：一次下载发布包构建

## 工程假设与边界

1. **主要交付形态**：Windows 10/11 上 PyInstaller onedir 发布包；开发态支持 Linux/macOS。
2. **Web 优先**：MVP 的自动化执行器针对 Web；桌面端已提供原生截屏与执行器扩展点，但未内置完整桌面控件树操作。
3. **截图标注**：完全内置 Pillow，无外部截图应用依赖；桌面软件模式使用原生截屏。
4. **Demo**：离线启发式保证零配置跑通；真实项目建议配置云端或本地模型以提升规划与文案质量。
5. **数据库**：SQLite 是零配置路径；PostgreSQL / MySQL / Oracle / SQL Server / MongoDB / Redis 需要对应 extra，例如 `pip install -e ".[all-db]"`。
6. **运行目录包含测试数据与测试账号**：`runs/` 已在 `.gitignore` 中排除，请勿把运行目录提交到 Git 或公开分享。
7. **生产红线**：数据库工具拒绝生产环境；仍未覆盖所有企业内网代理/SSO/MFA 场景，遇到验证码可使用 `--interactive-takeover` 人工接管。

## License

MIT。截图标注由本项目内置 Pillow 实现；详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
