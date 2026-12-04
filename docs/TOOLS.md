# 内置工具与 MCP

## 1. 设计原则

- 工具是**标准、可审计**的 Pydantic 输入模型 + 同步 handler，不暴露任意 Python 执行。
- 数据库写操作没有“裸 SQL”工具；造数使用参数化 INSERT，清理使用主键条件删除。
- 任务前强制整库备份；备份失败中止任务；备份路径与 SHA256 写入运行产物。
- 所有只读 SQL 在执行前通过 `SqlGuard`，执行决策写入 `artifacts/sql_audit.jsonl`。
- 只读校验只允许单条 `SELECT` / `WITH`。
- 所有工具结果都带 `ok / data / message / error / artifacts / elapsed_ms`；错误不会让 MCP Server 崩溃。
- 工具可通过 CLI、Python API、MCP stdio 三种方式调用。

## 2. CLI

```bash
spec2manual tools list
spec2manual tools list --json
spec2manual tools call db_introspect_schema --args '{"include_ddl": true}'
spec2manual tools call db_seed_test_data --args @seed.json
spec2manual tools call image_annotate --args '{"source_path":"shot.png","annotations":[{"type":"rect","x":10,"y":10,"w":200,"h":60}]}'
```

`--args @file.json` 从文件读取参数。退出码：`0` 成功，`1` 工具失败。

## 3. 数据库工具

### 3.1 `db_test_connection`

```json
{"dsn": null, "environment": "test"}
```

返回目标摘要（密码脱敏）、SQLite/PG/MySQL 版本、表数量与表名。SQLite 文件不存在会拒绝，不会隐式建库。

### 3.2 `db_backup`

```json
{"label": "pre-task"}
```

任务前整库备份。SQLite 使用文件级 snapshot；PostgreSQL/MySQL 优先调用 `pg_dump`/`mysqldump`；缺失时回退逻辑 JSON；MongoDB/Redis 使用驱动整库导出。返回 `path / format / size_bytes / sha256 / tables`。

### 3.3 `db_restore_backup`

```json
{"backup_path": "runs/x/backups/pre-task.db"}
```

读取同目录 manifest（或显式 `manifest_path`），校验 SHA256 与 DSN 后恢复整个数据库。属于显式恢复操作，仍强制测试环境与 `allow_writes=true`。

### 3.4 `db_introspect_schema`

```json
{"include_ddl": true, "include_row_counts": false}
```

返回：

```json
{
  "dialect": "sqlite",
  "tables": [
    {
      "name": "tasks",
      "columns": [{"name": "id", "type": "INTEGER", "nullable": false, "primary_key": true}],
      "foreign_keys": [{"columns": ["project_id"], "referred_table": "projects", "referred_columns": ["id"]}],
      "indexes": []
    }
  ],
  "ddl": {"tasks": "CREATE TABLE tasks (...);"}
}
```

同时写入运行目录 `artifacts/db_schema.json` 与 `db_schema.md`。

### 3.5 `db_suggest_seed_plan`

根据真实表结构推导保守的造数计划，写入 `artifacts/seed_rules.suggested.yaml`。建议人工复核字段语义、唯一约束与业务规则后再使用。

### 3.6 `db_seed_test_data`

```json
{
  "plan_path": "tests/seed_rules.yaml",
  "session_id": "my-seed-1",
  "snapshot": true,
  "dry_run": false
}
```

也可直接传 `plan` 对象。返回：

```json
{
  "session_id": "my-seed-1",
  "mode": "snapshot",
  "tables": {"users": 1, "projects": 1, "tasks": 2},
  "aliases": {"qa_user": {"id": 1, "username": "qa_auto", "password": "demo123"}},
  "inserts": [{"table": "users", "pk_column": "id", "pk": 1, "preview": {"password": "***"}}]
}
```

安全：

- 需要 `allow_writes=true` 且测试环境；
- SQLite 默认创建快照，失败/清理时恢复；
- 唯一冲突会换 `seq` 重试；仍失败回滚并提示修改规则。

> 工具结果通过 MCP/CLI 输出时会对 `password` 等字段脱敏，但运行目录内的 `seed_session.json` 与 `state.json` 需要模板变量真实密码，因此包含测试凭据。请保护 `runs/`。

### 3.7 `db_validate`

```json
{
  "checks": [
    {
      "name": "任务已完成",
      "sql": "SELECT status FROM tasks WHERE title = :title",
      "params": {"title": "验收任务-001"},
      "expect": {"min_rows": 1, "max_rows": 5, "first_row": {"status": "done"}}
    }
  ]
}
```

只允许 `SELECT/WITH`；禁止注释、多条语句、DDL、`FOR UPDATE`、恒真条件；返回每条检查的 SQL、行、耗时、原因。

### 3.8 `db_cleanup`

```json
{"session_id": "my-seed-1"}
```

- SQLite 快照模式：恢复快照（包括页面操作新建的数据）；
- Journal 模式：按会话记录的主键执行参数化删除；
- 已清理会话会返回 `already_cleaned`，不会重复删除。

### 3.9 `db_list_seed_sessions`

列出最近造数会话、模式、表计数、清理时间，便于审计与断点排障。MCP/CLI 输出会脱敏 `password` 等敏感键；运行目录内的原始会话文件仍包含测试凭据，请保护 `runs/`。

### 3.10 非关系型数据库

MongoDB / Redis 通过同一组工具入口路由到 `NoSqlService`：

- `db_test_connection`：ping + 集合/键空间统计；
- `db_introspect_schema`：集合字段采样 / Redis key 类型采样；
- `db_seed_test_data`：Mongo 文档插入（记录 `_id`）/ Redis hash 写入（记录 key）；
- `db_validate`：Mongo 使用 `collection` + `filter`，Redis 使用 `collection` 作为 key pattern；
- `db_cleanup`：按记录的 `_id` / key 删除；
- `db_backup` / `db_restore_backup`：驱动 JSON 整库导出/恢复。

安装驱动：`pip install -e ".[mongodb]"`、`.[redis]` 或 `.[all-db]`。

## 4. 截图工具

### 4.1 `image_annotate`

```json
{
  "source_path": "runs/x/evidence/step-01.png",
  "output_path": "runs/x/evidence/step-01-annotated.png",
  "annotations": [
    {"type": "rect", "x": 100, "y": 80, "w": 300, "h": 60, "color": "#FF3B30", "strokeWidth": 4},
    {"type": "arrow", "from": [600, 500], "to": [900, 300], "color": "#FF453A"},
    {"type": "text", "x": 120, "y": 260, "text": "① 点击删除", "bgColor": "#0B1220CC"},
    {"type": "step", "x": 930, "y": 320, "index": 1}
  ]
}
```

支持：`rect/ellipse/arrow/line/pen/text/highlight/mosaic/step`，内置别名与颜色格式。

### 4.2 `screen_capture_annotated`

截取主屏/指定区域并可选标注。完全由 Pillow/ImageGrab 实现。Linux 无桌面会话时建议只使用浏览器截图。

## 5. MCP stdio Server

启动：

```bash
spec2manual mcp
```

支持的 JSON-RPC 方法：

- `initialize`（协议版本 2024-11-05 ~ 2025-11-25）
- `notifications/initialized`
- `ping`
- `tools/list`
- `tools/call`
- `server/discover`

Claude Desktop / Cursor 配置：

```json
{
  "mcpServers": {
    "spec2manual": {
      "command": "spec2manual",
      "args": ["mcp", "--config", "D:\\project\\spec2manual.yaml"]
    }
  }
}
```

示例调用：

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{
  "name":"db_introspect_schema",
  "arguments":{"include_ddl":true}
}}
```

MCP 输出只写 stdout；日志写 stderr，避免污染协议流。

## 6. 安全边界

| 风险 | 控制 |
| --- | --- |
| 误连生产库 | 环境白名单、生产标识拦截、主机/库名白名单 |
| 误写生产库 | `allow_writes` 双重开关；工具默认只读 |
| 任意 SQL 删除/DDL | 写路径无裸 SQL；校验只读；清理主键条件 |
| 无条件 DELETE | 禁止（未提供该入口；SqlGuard 也会拒绝） |
| 生产数据污染测试 | 造数记录会话与快照；默认回滚 |
| 敏感信息泄露 | 日志/config/工具输出脱敏；`sensitive` 步骤证据隐藏 |
| 模板注入 | 只解析点路径变量，不执行表达式 |
| MCP 工具越权 | 工具 Schema 固定；数据库策略仍在服务端校验 |

## 7. 扩展工具

```python
from pydantic import BaseModel
from spec2manual.tools.registry import build_default_registry, ToolContext, ToolResult

class MyInput(BaseModel):
    value: str

registry = build_default_registry()
registry.register(
    name="my_tool",
    title="我的工具",
    description="...",
    input_model=MyInput,
    tags=("custom",),
)(my_handler)
```

注册后会自动出现在 `spec2manual tools list` 与 MCP `tools/list` 中。
