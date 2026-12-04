# 云舟任务台 · Demo

这是一个**仅用于自动化验收与手册生成演示**的零依赖项目：

- Python 标准库 `http.server` + SQLite；
- 前端为原生 HTML/CSS/JS；
- 数据表：`users / projects / tasks`；
- 测试账号由造数规则生成：`qa_auto / demo123`；
- 默认数据在 Demo 结束后按 SQLite 快照回滚。

> ⚠️ 密码为明文、接口无 CSRF/限流、仅监听 127.0.0.1。请勿将其用于生产环境。

## 手动启动

```bash
python app.py --port 8000 --db data/app.db
# http://127.0.0.1:8000
```

首次启动会执行 `schema.sql` 建表。没有种子数据时无法登录；可以通过 Spec2Manual 造数模块写入：

```bash
spec2manual tools call db_seed_test_data \
  --config examples/demo-taskboard/spec2manual.yaml \
  --args '{"plan_path":"seed_rules.yaml","allow_writes":true}'
```

## 自动化入口

项目根目录的 `operation_path.yaml` 描述了完整业务闭环：

1. 打开登录页；
2. 输入 `qa_auto` / `demo123`；
3. 进入项目任务看板；
4. 新建任务（标题为运行期生成的唯一值）；
5. 按标题检索；
6. 标记完成；
7. 只读 SQL 校验 `status=done` 与 `completed_at`。

运行：

```bash
spec2manual demo
```

也可以使用项目内自带的 standalone 配置走通用工作流：

```bash
spec2manual run --config examples/demo-taskboard/spec2manual.yaml
```

该配置把产物写到仓库根的 `runs/demo-standalone/`，不会复制 Demo 工作区；`spec2manual demo` 则会为每次运行复制一个隔离工作区。

## 文件

| 文件 | 说明 |
| --- | --- |
| `app.py` | HTTP Server + JSON API + SQLite |
| `schema.sql` | 表结构 |
| `docs/PRD.md` | 演示需求规格 |
| `seed_rules.yaml` | 造数规则 |
| `operation_path.yaml` | Playwright 操作路径 + DB 校验 |
| `templates/` | 登录页与看板 |
| `static/` | 样式与前端逻辑 |
| `data/app.db` | 首次启动自动生成（不提交） |
