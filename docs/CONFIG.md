# 配置参考

## 1. 配置优先级

```text
内置默认值
  → ~/.spec2manual/config.yaml（用户级，Windows 为 %APPDATA%\Spec2Manual\config.yaml）
  → <project>/spec2manual.yaml（项目级）
  → --config 指定文件
  → 环境变量
  → CLI 参数
```

项目级与用户级配置使用深度合并；项目级覆盖用户级同名字段，但未写的字段会保留默认值。Demo 使用程序化配置，不读取用户级 YAML。

## 1.1 三种输入模式

```bash
# 1) PRD + 已运行系统
spec2manual run --prd docs/PRD.md --url http://127.0.0.1:8000 --confirm-test-db

# 2) PRD + 源码（可自动启动）
spec2manual run --prd docs/PRD.md --source . --config spec2manual.yaml

# 3) 仅源码（无运行入口时生成静态手册）
spec2manual run --source . --offline
```

PRD 可以是 `.md / .txt / .docx / 文本型 .pdf`。PDF 若为扫描件会提示先 OCR。桌面程序使用 `--program` + `--program-arg`，MVP 支持截屏和显式坐标/键鼠动作。

## 2. 最小项目配置

```yaml
project:
  name: 我的业务系统
  prd: docs/PRD.md
  source_dir: .

target:
  start_command: "{python} manage.py runserver --noreload 127.0.0.1:{port}"
  cwd: .
  base_url: "http://127.0.0.1:{port}"
  health_path: /health/

database:
  dsn: "sqlite:///data/test_app.db"
  environment: test
  allow_writes: true

llm:
  default_provider: cloud
  providers:
    cloud:
      type: cloud
      base_url: https://api.deepseek.com/v1
      model: deepseek-chat
      api_key_env: SPEC2MANUAL_API_KEY
```

`start_command` 支持占位符：

| 占位符 | 值 |
| --- | --- |
| `{python}` | 当前解释器（打包后为内置运行时） |
| `{port}` | 自动分配的空闲端口 |
| `{db}` | SQLite DSN 中的文件路径（非 SQLite 为空） |
| `{cwd}` | `target.cwd` 的绝对路径 |
| `{base_url}` | 本次运行的基础 URL |

如果目标服务已经在运行，可以不写 `start_command`，只配置 `base_url`，系统会做健康检查后 attach。

## 3. `project`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `name` | 空 | 项目名称；空时用目录名 |
| `prd` | 空 | `.md` / `.txt` / `.docx` / 文本型 `.pdf` |
| `source_dir` | 空 | 目标源码目录；与 `prd` 可只提供其一（仅源码模式） |
| `operation_path` | 空 | 手工操作路径 YAML；空则自动规划 |
| `seed_plan` | 空 | 造数规则 YAML；优先级低于 `database.seed_plan`？实际取 `project.seed_plan` 优先 |
| `description` | 空 | 备注 |

## 4. `target`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `name` | `target-app` | 应用名 |
| `type` | `web` | `web / desktop / existing` |
| `source_dir` | 空 | 目标源码目录；空表示纯 PRD+URL/程序模式 |
| `cwd` | `.` | 启动命令工作目录 |
| `start_command` | 空 | 启动命令；留空则 attach 或进入源码静态模式 |
| `program` | 空 | 桌面程序可执行文件；设置后使用桌面截屏执行器 |
| `program_args` | `[]` | 桌面程序启动参数 |
| `health_path` | `/health` | 健康检查路径 |
| `base_url` | 空 | 基础 URL，可含 `{port}` |
| `startup_timeout_s` | 45 | 启动等待秒数 |
| `shutdown_timeout_s` | 8 | 停止超时 |
| `env` | `{}` | 附加环境变量 |
| `log_file` | `app.log` | 保留字段；实际日志写入运行目录 |
| `attach_to_existing` | false | 预留 |

目标服务 stdout/stderr 写入 `runs/<run_id>/logs/target-app.log`。

## 5. `database`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | true | 关闭后跳过内省与造数 |
| `dsn` | 空 | SQLite / PostgreSQL / MySQL / MariaDB / Oracle / SQL Server / MongoDB / Redis（见下方示例） |
| `environment` | `test` | 仅允许 `test/testing/qa/ci` |
| `allow_writes` | false | 写入二次开关 |
| `require_confirmation` | true | 任务前要求 CLI 确认目标为开发/测试库 |
| `confirmed_test_database` | false | 显式确认标记；真实项目建议保持 false，由 CLI 确认 |
| `allowed_hosts` | `["127.0.0.1","localhost"]` | 网络库主机白名单（fnmatch） |
| `allowed_databases` | `test_*` 等 | 网络库名白名单（fnmatch） |
| `allowed_sqlite_roots` | `["."]` | SQLite 文件允许根目录 |
| `allowed_redis_db_indices` | `["0"]`..`["9"]` | Redis DB 索引白名单 |
| `seed_plan` | 空 | 造数 YAML |
| `snapshot_mode` | `auto` | `auto/snapshot/journal/none`；SQLite 默认快照 |
| `snapshot_dir` | 空 | 快照目录；空则运行目录 `db_sessions/snapshots` |
| `max_rows` | 1000 | 校验返回行上限 |
| `query_timeout_s` | 10 | 连接/查询超时 |
| `cleanup_on_finish` | true | 任务结束回滚 |
| `retain_session_on_failure` | true | 保留会话日志用于排查 |
| `session_store` | 空 | 预留 |
| `echo_sql` | false | SQLAlchemy 回显 SQL |
| `connect_timeout_s` | 10 | 网络数据库连接超时 |

### 支持的数据库

| 类型 | DSN 示例 | 安装 |
| --- | --- | --- |
| SQLite | `sqlite:///data/test_app.db` | 内置 |
| PostgreSQL | `postgresql+psycopg://user:pass@host:5432/test_app` | `.[postgres]` |
| MySQL/MariaDB | `mysql+pymysql://user:pass@host:3306/test_app` | `.[mysql]` |
| Oracle | `oracle+oracledb://user:pass@host:1521/?service_name=TEST` | `.[oracle]` |
| SQL Server | `mssql+pyodbc://user:pass@host:1433/test_app?driver=ODBC+Driver+18+for+SQL+Server` | `.[mssql]` |
| MongoDB | `mongodb://user:pass@host:27017/test_app` | `.[mongodb]` |
| Redis | `redis://localhost:6379/0` | `.[redis]` |

全部驱动：`pip install -e ".[all-db]"`。SQLite 文件必须已存在（由目标应用建库）。工具不会隐式创建数据库或表。MongoDB/Redis 的备份使用驱动导出；SQL 数据库优先使用原生 dump，缺失时回退整库逻辑 JSON 备份。

### 备份与恢复

任务一旦配置数据库：

1. CLI 展示脱敏 DSN，要求确认开发/测试库；非交互环境必须 `--confirm-test-db`。
2. 目标服务就绪后，在任何内省/造数前执行整库备份。
3. 备份失败 → 任务立即中止，不会合成手册。
4. 控制台、运行摘要、`artifacts/backup.json` 给出备份路径与 SHA256。
5. 默认任务结束自动恢复备份；`spec2manual restore <run>` / `spec2manual clean <run>` 可一键恢复。

### 造数规则

```yaml
version: 1
seed: 20261204
prefix: QA
tables:
  users:
    alias: qa_user
    count: 1
    columns:
      username: { generator: constant, value: qa_auto }
      password: { generator: constant, value: demo123 }
      display_name: { generator: constant, value: 验收专员 }
      role: { generator: constant, value: member }
  projects:
    alias: qa_project
    count: 1
    columns:
      name: { generator: constant, value: 演示项目 }
      owner_id: { generator: reference, alias: qa_user, column: id }
```

生成器：`auto`、`constant`、`pattern`（`{seq}`）、`choice`、`int`、`float/decimal`、`bool`、`date`、`datetime`、`now`、`email`、`phone`、`uuid`、`sequence`、`reference`。

未显式声明的字段按名称/类型自动推断；外键优先复用前面表插入的别名行，没有别名时查询父表首行；仍无法满足约束则失败并回滚，提示补充规则。

## 6. `llm`

```yaml
llm:
  default_provider: cloud
  fallback_provider: offline      # offline = 使用规则兜底
  offline_mode: false
  providers:
    cloud:
      type: cloud                 # cloud / openai_compatible / ollama / lmstudio / vllm
      label: DeepSeek
      protocol: chat              # chat / responses / anthropic / gemini
      base_url: https://api.deepseek.com/v1
      model: deepseek-chat
      models: [deepseek-chat, deepseek-reasoner]
      api_key_env: SPEC2MANUAL_API_KEY
      # api_keys: ["sk-key-1", "sk-key-2"]  # 自动轮换（也可用 SPEC2MANUAL_API_KEYS 逗号分隔）
      extra_headers: {}
      supports_vision: false
      temperature: 0.2
      max_tokens: 4096
      timeout_s: 120
      max_attempts: 2
      supports_json_mode: true
      extra_headers: {}
  stages:
    planning: cloud
    extraction: cloud
    writing: cloud
    vision: vision
  retry:
    max_attempts: 2
    base_delay_s: 1.2
    structured_attempts: 2
    timeout_s: null
  context_chars:
    prd: 14000
    source: 10000
    steps: 5000
    manual: 9000
```

Provider `type` 语义：

| type | 默认 Base URL | 默认模型 |
| --- | --- | --- |
| `cloud` | `https://api.openai.com/v1` | `gpt-4o-mini` |
| `ollama` | `http://127.0.0.1:11434/v1` | `qwen2.5:7b` |
| `lmstudio` | `http://127.0.0.1:1234/v1` | `local-model` |
| `vllm` | `http://127.0.0.1:8000/v1` | `local-model` |
| `openai_compatible` | 必须显式填写 | 必须显式填写 |

`protocol` 支持四种主流协议：

| protocol | 请求形态 | 默认端点 |
| --- | --- | --- |
| `chat` | OpenAI Chat Completions | `/chat/completions` |
| `responses` | OpenAI Responses API | `/responses` |
| `anthropic` | Anthropic Messages | `/v1/messages` |
| `gemini` | Google Generative Language | `/v1beta/models/{model}:generateContent` |

`label` 仅用于 UI 显示；`models` 是可选的上游模型列表；`api_keys` 支持多个 Key 自动轮换，也支持 `SPEC2MANUAL_API_KEYS` 环境变量。

使用 **OpenCode Go**（`https://opencode.ai/inference/go/...`）时，程序会自动发送 `x-opencode-session` 会话头和 `Spec2Manual/0.1` User-Agent，不需要手动配置自定义请求头。OpenCode Go 如果缺少会话头会返回 HTTP 400 `MissingSessionID`。

连接性测试只发送极小请求（`max_tokens=8`）：

```bash
spec2manual doctor --live
# 或桌面工作台「设置 → 测试连接（约 8 tokens）」
```

环境变量：

| 变量 | 作用 |
| --- | --- |
| `SPEC2MANUAL_API_KEY` | 云端 Provider 默认 Key |
| `SPEC2MANUAL_BASE_URL` / `SPEC2MANUAL_MODEL` | 覆盖 cloud |
| `SPEC2MANUAL_LOCAL_BASE_URL` / `SPEC2MANUAL_LOCAL_MODEL` | 覆盖 local |
| `SPEC2MANUAL_API_KEYS` | 多个云端 Key，逗号分隔，自动轮换 |
| `SPEC2MANUAL_PROVIDER` | 默认 Provider 并将全部阶段指向它 |
| `SPEC2MANUAL_OFFLINE=1` | 强制离线 |
| `SPEC2MANUAL_LOG_LEVEL` | 日志级别 |
| `SPEC2MANUAL_HOME` | 用户配置目录 |
| `SPEC2MANUAL_FONT` | 标注字体路径 |

API Key 也可以写在 `providers.<name>.api_key`，但推荐环境变量。`config.public.json`、日志、MCP 工具返回会脱敏。

## 7. `screenshot`

```yaml
screenshot:
  max_annotations: 200
  native:
    font_path: ""                 # 留空自动查找微软雅黑/黑体/Noto CJK
    dpi_aware: true
  style:
    step_color: "#FF3B30"
    rect_color: "#FF3B30"
    text_color: "#FFFFFF"
    text_bg: "#0B1220D9"
    font_size: 22
    step_size: 34
    stroke_width: 4
    margin: 10
```

截图与标注完全由 Pillow 内置实现，不依赖外部截图应用。浏览器截图由 Playwright 生成，桌面截图由 Pillow ImageGrab 生成；支持矩形、椭圆、箭头、连线、画笔、文字、高亮、马赛克和步骤序号。

## 8. `automation`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `headless` | true | 后台无头浏览器；不抢焦点，用户可继续处理其他工作 |
| `browser_channel` | 空 | 指定 `msedge` / `chrome`；空则自动 |
| `auto_install_browser` | true | 缺失时下载 Chromium |
| `viewport_width/height` | 1440/900 | 截图分辨率 |
| `device_scale_factor` | 1.0 | 与标注坐标相关，建议保持 1 |
| `locale` | `zh-CN` | 浏览器语言 |
| `navigation_timeout_ms` | 20000 | 导航超时 |
| `action_timeout_ms` | 10000 | 单动作超时 |
| `step_retries` | 1 | 单步重试次数 |
| `continue_on_error` | true | 单步失败后继续 |
| `screenshot_after_each_step` | true | 默认每步截图 |
| `full_page_screenshot` | false | 整页截图（标注坐标可能偏移，谨慎） |
| `vision_verify` | false | 是否调用视觉模型复核 |
| `manual_takeover` | false | 预留；操作路径步骤也可单独设置 |
| `slow_mo_ms` | 0 | 调试用 |
| `user_agent` | 空 | 自定义 UA |

## 9. `workflow` / `output`

```yaml
workflow:
  runs_dir: runs
  max_stage_attempts: 1
  fail_fast: true
  cleanup_on_finish: true
  keep_workspace: true
  skip_stages: []
  force_stages: []
  seed: 20261204

output:
  dir_name: output
  user_manual_name: 用户操作手册
  training_manual_name: 培训手册
  formats: ["md", "docx"]
  docx_author: Spec2Manual Agent
  docx_company: Spec2Manual
  primary_color: "1F4E79"
  include_screenshots: true
```

`runs_dir` 相对配置文件目录解析；命令行 `--runs-dir` 优先。

## 10. 操作路径 YAML

```yaml
version: 1
name: 核心业务闭环
start_url: "{{ base_url }}/"
steps:
  - id: login
    title: 登录系统
    action: fill
    selector: "[data-testid=username]"
    value: "{{ test_data.qa_user.username }}"
    feature: 登录系统
    capture: true
    include_in_manual: true
  - id: submit
    title: 提交登录
    action: click
    selector: "[data-testid=login-btn]"
    feature: 登录系统
    capture: false
  - id: dashboard
    title: 进入看板
    action: wait_for
    selector: "[data-testid=dashboard]"
    feature: 项目任务看板
    capture: true
validations:
  - name: 登录成功
    sql: "SELECT COUNT(*) AS cnt FROM users WHERE username = :u"
    params: { u: "{{ test_data.qa_user.username }}" }
    expect: { min_rows: 1, first_row: { cnt: 1 } }
```

支持 Web 动作：`goto / fill / click / select / press / hover / wait_for / assert_text / assert_visible / screenshot / scroll / check / uncheck / upload / wait / evaluate`。

桌面程序使用 `--program` 启动后，可用 `desktop_*` 动作（需要 `pip install -e ".[desktop]"`）：

```yaml
steps:
  - id: shot
    title: 截取软件主界面
    action: desktop_click
    x: 420
    y: 260
    capture: true
  - id: input
    title: 输入名称
    action: desktop_type
    value: QA 演示
    capture: true
  - id: save
    title: 保存
    action: desktop_hotkey
    keys: ["ctrl", "s"]
    capture: true
```

纯截屏动作 `goto/wait/screenshot` 不依赖 PyAutoGUI；键鼠动作依赖 PyAutoGUI/Pyperclip，未安装时会明确标记失败。

可用模板变量：

- `{{ base_url }}`
- `{{ test_title }}`
- `{{ test_data.<alias>.<column> }}`
- `{{ run_id }}`、`{{ project }}`

字符串整体是一个占位符时保留原类型（例如 ID 保持整数）；混合文本时转为字符串。未知变量会直接报错，不进行静默替换。

## 11. 配置快照

每个运行目录会写：

- `artifacts/config.resolved.yaml`：完整配置（API Key 为空、`api_key_env` 保留）；
- `artifacts/config.public.json`：脱敏配置，供排障与审计。

如果使用项目配置内的明文 `api_key` 而不是环境变量，`resume` 时可能读不到密钥；建议始终使用环境变量或运行时 `--config` 指定原配置。
