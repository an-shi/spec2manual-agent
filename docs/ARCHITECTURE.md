# 架构设计

## 1. 目标与约束

`spec2manual-agent` 解决的是**可复核交付**问题，而不是“生成一段看起来像文档的文字”。因此设计上优先保证：

1. **真实执行**：文档中的截图与输入来自本次运行，不是占位图。
2. **阶段可恢复**：任何阶段失败或人工中断，都能从检查点继续。
3. **上下文可控**：源码索引与 Prompt 预算分离，避免大型仓库撑爆模型上下文。
4. **安全默认**：数据库只读优先、写操作双重开关、生产环境拒绝连接。
5. **一次下载**：发布包内含 Python 运行时、依赖、浏览器与 Demo；用户不需要拼装 MCP、Node、数据库。
6. **低耦合**：LLM、执行器、数据库、截图、渲染器都通过明确接口互相组合，可单独替换。

非目标：

- 不做完整测试管理平台（用例库、缺陷跟踪、CI 编排）。
- MVP 不做桌面控件树级自动化（保留截屏与执行器扩展点）。
- 不保证任意 PRD 都能零人工生成 100% 正确的操作路径；无法识别的控件会以失败证据 + 手册警告呈现。

## 2. 总体数据流

```mermaid
flowchart LR
  A[PRD] --> C[解析与索引]
  B[目标源码] --> C
  C --> D[Operation Path]
  C --> E[Seed Plan]
  D --> F[启动目标应用]
  E --> G[数据库沙箱造数]
  F --> H[Playwright 执行]
  G --> H
  H --> I[截图 + 标注]
  H --> J[页面文本/输入/结果证据]
  G --> K[只读 SQL 校验]
  I --> L[双手册合成]
  J --> L
  K --> L
  L --> M[MD / DOCX]
  H --> N[state.json 检查点]
```

四个阶段与用户需求中的四步一一对应：

| 阶段 | 代码 | 输入 | 输出 |
| --- | --- | --- | --- |
| `align` | `workflow/stages/align.py` | PRD、源码目录、URL/程序、可选人工路径/造数规则 | PRD JSON、源码索引、对齐矩阵、操作路径、造数规则；仅源码时从索引推断 PRD |
| `environment` | `workflow/stages/environment.py` | 对齐产物、目标配置、数据库配置 | 目标进程句柄、健康状态、DB Schema、造数会话、测试数据 |
| `execute` | `workflow/stages/execute.py` | 操作路径、测试数据、浏览器配置 | 每步截图、执行证据、DB 校验结果 |
| `compose` | `workflow/stages/compose.py` | PRD、对齐、执行证据、模型配置 | 用户手册、培训手册、交付说明、manifest |
| `cleanup` | `workflow/engine.py::_finalize` | 环境句柄、造数会话 | 停止进程、恢复快照/删除注入数据 |

## 3. 模块边界

### 3.0 桌面壳（`gui/`）

桌面界面由 `gui/webui.py` 暴露 `js_api`，`gui/web/` 中的 HTML/CSS/JS 负责渲染；任务仍在 Python 线程中执行，页面只轮询快照。项目文件夹持久化在 `desktop_projects.json`，会话通过 `project` 字段归档；对话页通过 `send_message` 调用入口 Agent，由 `gui/chat.py` 检查工作区并决定提问或启动任务。PySide6 与 Tkinter 是兼容回退，不是默认入口。

### 3.1 配置层（`config.py`）

配置来源按优先级叠加：

```text
内置默认值
  → ~/.spec2manual/config.yaml
  → <project>/spec2manual.yaml
  → --config 指定文件
  → 环境变量（SPEC2MANUAL_*）
  → CLI 参数
```

所有相对路径按**最终生效配置文件所在目录**解析；Demo 与测试使用绝对路径，保证运行目录可迁移。LLM Provider 配置与阶段路由是独立的两层：`providers` 定义“能用什么”，`stages` 定义“哪个任务用哪个”。

### 3.2 LLM 抽象（`llm/`）

```python
class LlmProvider(ABC):
    def complete(messages, temperature, max_tokens, json_mode, timeout_s) -> LlmResponse
```

- `OpenAICompatProvider`：兼容 OpenAI Chat Completions；云端与本地共用同一实现。
- `LlmRouter`：阶段 → Provider；处理不可用、`fallback_provider`、vision 能力检查。
- `LlmService`：工作流使用的门面；LLM 不可用时返回 `None`，由阶段规则兜底，不中断全局。
- `structured.py`：剥离代码围栏、提取平衡 JSON、尾逗号修复、Python 字面量安全转换、Pydantic 校验；校验失败会把错误反馈给模型重试。
- `context.py`：字符预算裁剪，优先保留头尾与关键片段。
- `extraction` 阶段实际用于：从 PRD + 源码表结构生成造数规则草案（表名/列名会先与索引校验，非法项丢弃），规划阶段负责操作路径，writing 阶段负责手册叙事。

**视觉降级**：`requires_vision=True` 时，如果当前阶段模型不支持图片，Router 尝试 `llm.stages.vision` 对应 Provider；仍不支持则抛 `VisionUnsupported`，执行阶段捕获并转为 DOM 文本分析，同时写警告。

### 3.3 源码索引（`scanner/`）

索引只保留“规划需要的最小结构”：

- 文件树（最多 500 项，忽略依赖/构建/二进制）；
- 路由与页面：FastAPI/Flask、Express/Nest、Spring、React/Vue Router、标准库 HTTP Handler；
- 实体：SQLAlchemy、JPA、Prisma、TypeORM；
- SQL DDL 表与列；
- 按需代码片段检索（关键词 + 行号上下文，限定字符预算）。

PRD 解析支持 `.md/.txt/.docx`；标题编号会被归一化（`4.1 登录系统` → `登录系统`），保证操作路径中的 `feature` 与 PRD 功能点可以精确对齐。

### 3.4 操作路径（`workflow/planner.py`、`workflow/models.py`）

`OperationPath` 是执行器与文档生成器之间的核心契约：

```yaml
steps:
  - id: fill-username
    title: 输入测试账号
    action: fill
    selector: "[data-testid=username]"
    value: "{{ test_data.qa_user.username }}"
    feature: 登录系统
    sensitive: false
    capture: true
    include_in_manual: true
validations:
  - name: 状态回写
    sql: "SELECT status FROM tasks WHERE title = :title"
    params: { title: "{{ test_title }}" }
    expect: { min_rows: 1, first_row: { status: done } }
```

- 优先使用人工维护的 `operation_path.yaml`；
- 否则 LLM 结合 PRD、路由与代码片段规划；
- 仍失败则生成“路由巡检”路径并标记需人工复核；
- 变量渲染只支持 `{{ dotted.path }}`，不执行任意表达式，避免模板注入。

### 3.5 浏览器执行器（`automation/browser.py`）

- 浏览器启动策略：内置 Chromium → 系统 Edge → Chrome → 按需下载 Chromium。
- 每个动作有独立超时；失败按 `step_retries` 重试；可选 `manual_takeover` 等待人工。
- 动作成功后即时采集：截图、页面 URL/标题、正文摘要、输入摘要、结果摘要、DOM 快照。
- 截图前计算控件 bounding box，自动生成「红色矩形 + 步骤徽章 + 文字标签」；也支持 YAML 显式 `annotations`。
- 密码字段 `sensitive: true` 时证据中只写 `******`，不会进入手册。

### 3.6 截图标注（`tools/screenshot/`）

- `schema.py`：内置标注模型与别名（`rectangle→rect`、`circle→ellipse`、`pixelate→mosaic`）。
- `renderer.py`：Pillow 实现全部矢量类型；中文优先使用微软雅黑/黑体/Noto CJK；自动处理多行文本底色、圆角、箭头头部、马赛克块。
- `service.py`：统一调用 Pillow 渲染器与原生截图；不依赖任何外部截图应用或 MCP 服务。
- 标注坐标以截图像素为单位；Playwright 截图使用 `scale="css"` 且 `device_scale_factor=1`，与 bounding box 对齐。

### 3.6.1 三种输入资源

`AppConfig` 允许 `project.prd` 与 `project.source_dir` 同时存在、只存在其一，或只存在源码：

- **PRD + URL**：源码索引为空，`target.type=existing`，环境阶段 attach 并健康检查；
- **PRD + 源码**：正常索引 + 可启动目标；
- **仅源码**：`derive_prd_from_source()` 从页面/接口/表推断功能点；无运行入口时 `execute` 生成静态证据并标注“未执行”，不伪造截图；
- **PRD/源码 + 桌面程序**：环境阶段启动 `target.program`，执行器切换到 `DesktopExecutor`（截屏 + 可选 PyAutoGUI）。

### 3.7 数据库沙箱（`tools/db/`）

```
input DSN + environment + allow_writes
        │
        ▼
resolve_target() ── 环境白名单、SQLite 根目录、生产标识、主机/库名白名单
        │
        ▼
make_engine() ── pool_pre_ping / connect timeout
        │
        ├─ backup()          强制整库备份（失败即中止）
        ├─ introspect()     只读 Schema + DDL
        ├─ SeedRunner       参数化 INSERT + 外键拓扑 + 唯一冲突重试
        ├─ SqlGuard + validate()  只读 SELECT 校验 + SQL 审计
        └─ cleanup()        SQLite 快照恢复 OR 主键日志删除
```

写入双重开关：`environment` 必须是测试环境，且 `allow_writes=true`。不暴露任意 SQL 执行工具；校验 SQL 只允许单条 `SELECT/WITH`。

支持关系型：SQLite、PostgreSQL、MySQL/MariaDB、Oracle、SQL Server；非关系型：MongoDB、Redis。SQL 路径统一走 SQLAlchemy，非关系型走 pymongo/redis-py 适配器；工具入口保持一致。

**任务前备份**：`DatabaseBackupManager` 在环境阶段、任何内省/造数之前创建整库备份（SQLite 文件 snapshot；PG/MySQL 原生 dump；缺失时逻辑 JSON；Mongo/Redis 驱动导出）。备份失败抛 `BackupError`，环境阶段失败，手册合成不会开始。备份路径/SHA256 写入 `artifacts/backup.json` 与运行摘要；`restore`/`clean` 支持一键恢复。`SqlAudit` 将每次 SQL 决策写入 `artifacts/sql_audit.jsonl`。

### 3.8 手册合成与导出（`compose/`）

- 中间模型 `ManualDocument → ManualSection → ManualBlock`，Markdown 与 DOCX 从同一份内容渲染，避免两套文案漂移。
- 用户手册：产品概述、快速开始、按功能点分组的操作步骤 + 截图、字段规范、FAQ、覆盖/校验附录。
- 培训手册：培训目标、业务背景与角色、Mermaid 业务流程、端到端案例、实操演练、错误与考核、术语附录。
- Markdown：相对图片路径 `assets/...`，可直接提交 Git 或在 IDE 预览。
- DOCX：A4、微软雅黑/宋体、封面、目录、页眉页脚页码、图片最大宽度限制、表头底色与重复行、Callout 底纹、静态目录 + 阅读指南。
- 图片先复制到 `output/assets`，因此即使数据库快照回滚、临时目录清理，手册图片仍然存在。

## 4. 检查点与断点续跑

`RunState` 持久化到 `runs/<run_id>/state.json`：

- 阶段状态：`pending/running/completed/failed/skipped`；
- 尝试次数、起止时间、错误、告警、阶段产物；
- 全局产物索引、上下文（测试数据、测试标题、覆盖度）；
- 环境句柄（pid、base_url、日志）；
- 数据库会话（session_id、dsn、mode、snapshot）；
- 清理报告、LLM 调用统计。

设计要点：

1. 每个阶段开始/结束都原子写 `state.json`（临时文件 + `os.replace`）。
2. 阶段失败默认 `fail_fast`，但 `execute` 内部单步失败可按配置继续，并在手册中披露。
3. `resume --from-stage compose` 只重跑合成；`--from-stage environment` 会先回滚旧造数会话，再启动新环境，避免“快照套快照”。
4. `--keep-data` 只跳过数据库回滚，仍然停止目标进程；`--keep-running` 保留进程并跳过数据库回滚以避免连接中的库被替换。
5. 事件流 `logs/events.jsonl` 与状态文件分离，便于审计。

## 5. 弹性和失败语义

| 失败点 | 行为 |
| --- | --- |
| 云端/本地模型不可用 | 警告，使用离线启发式；不阻塞 Demo |
| 本地模型 JSON 不合法 | 修复 + 重试；仍失败回退规则 |
| 视觉模型不支持图片 | 降级 DOM 文本，写警告 |
| 浏览器启动失败 | 尝试多个渠道/自动安装；仍失败给出 `setup --browsers` 指引 |
| 单步元素找不到 | 重试；仍失败截图留存，按配置继续或中断 |
| 验证码/高风险确认 | 检测或显式 `manual_takeover`；TTY 下等待人工，非 TTY 标记 blocked |
| 目标服务启动失败 | 捕获日志尾部，阶段失败；清理已启动资源 |
| 数据库校验失败 | 不阻断手册生成，但在证据与附录中标记未通过 |
| 造数失败 | 事务回滚；SQLite 额外恢复快照 |
| DOCX 渲染失败 | 阶段失败并保留 Markdown/证据，可 resume 重做 |

## 6. 防上下文爆炸

1. 源码先索引，Prompt 只放路由、表、实体摘要；
2. 需要代码片段时按关键词检索，最多 30 个片段、固定字符预算；
3. PRD/证据/字段规范分别裁剪，`ContextBudget` 控制总量；
4. 手册撰写只传每步标题、结果、页面摘要，不传整页 HTML；
5. 视觉分析最多取关键帧，失败即降级。

## 7. 安全模型

- **数据库**：生产环境拒绝、白名单、双重写开关、只读校验、快照/主键清理。
- **密钥**：YAML 推荐 `api_key_env`；`config.public.json` 与日志脱敏；快照配置不写 API Key。
- **运行目录**：含测试账号、测试 DSN、页面截图，`.gitignore` 已排除 `runs/`；对外分享前必须脱敏。
- **截图数据**：仅保存在本地运行目录；除用户显式配置的云端视觉模型外，不自动上传。
- **模板**：只解析 `{{ dotted.path }}`，不执行 Python/Jinja 代码。
- **进程**：仅停止本次运行记录的 PID；attach 模式不主动杀外部服务。

## 8. 扩展点

- **新 LLM Provider**：实现 `LlmProvider`，在 `AppConfig.llm.providers` 注册。
- **新数据库**：SQLAlchemy 方言即可接入；在 `sandbox.py` 增加主机/库白名单逻辑。
- **新动作**：在 `OperationStep.action` 与 `PlaywrightExecutor._perform` 增加分支。
- **桌面自动化**：实现与 `PlaywrightExecutor` 相同的 `execute(operation, context, base_url)` 接口，在阶段中替换执行器。
- **新手册章节**：在 `compose/manuals.py` 添加 `ManualBlock`，两个导出器自动支持。
- **新 MCP 工具**：在 `ToolRegistry` 注册 Pydantic 输入模型 + handler，CLI/MCP 自动可见。

## 9. 发布架构

```text
PyInstaller onedir
├─ Spec2Manual.exe
├─ _internal/
│  ├─ Python runtime + site-packages
│  ├─ ms-playwright/          # 随包 Chromium
│  ├─ examples/demo-taskboard # 一键 Demo
│  └─ spec2manual resources
├─ start-demo.cmd
├─ README.md / LICENSE
└─ docs/
```

运行时 `paths.resource_path()` 根据 `sys._MEIPASS` 定位资源；`browser._configure_bundled_browser()` 设置 `PLAYWRIGHT_BROWSERS_PATH` 指向随包浏览器。构建细节见 [PACKAGING.md](PACKAGING.md)。
