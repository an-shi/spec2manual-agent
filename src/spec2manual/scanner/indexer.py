"""Low-token source indexer: routes, pages, entities, SQL DDL, file tree.

The index is deliberately heuristic and cheap. It is not a compiler: the goal
is to give the planner enough structure without dumping the repository into the
LLM context. Specific snippets can be retrieved on demand.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from spec2manual.scanner.models import (
    EntityEntry,
    FileEntry,
    RouteEntry,
    SourceIndex,
    TableEntry,
)
from spec2manual.utils import one_line, utc_now_iso

IGNORE_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", "target", ".idea", ".vscode", ".next", ".nuxt", "coverage",
    "htmlcov", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".gradle", "vendor",
    ".spec2manual", "runs", "data", "static", "public", "assets", "migrations",
}
TEXT_EXTENSIONS = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "tsx", ".jsx": "jsx", ".vue": "vue", ".svelte": "svelte",
    ".java": "java", ".kt": "kotlin", ".go": "go", ".cs": "csharp", ".php": "php",
    ".rb": "ruby", ".rs": "rust", ".sql": "sql", ".prisma": "prisma", ".html": "html",
    ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".toml": "toml", ".md": "markdown",
}
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 4000
MAX_TEXT_CACHE_BYTES = 24 * 1024 * 1024

ROUTE_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"@([A-Za-z_]\w*)\.(get|post|put|delete|patch|route)\(\s*(?:path\s*=\s*)?[\"']([^\"']+)[\"']", re.I), "python", "api"),
    (re.compile(r"\b(?:app|router|server|api)\.(get|post|put|delete|patch|all)\(\s*[`'\"]([^`'\"]+)[`'\"]", re.I), "node", "api"),
    (re.compile(r"@(Get|Post|Put|Delete|Patch|Request)Mapping\(\s*(?:value\s*=\s*)?\{?\s*[\"']([^\"']*)[\"']", re.I), "spring", "api"),
    (re.compile(r"<Route\b[^>]*\bpath=[\"']([^\"']+)[\"']", re.I), "react", "page"),
    (re.compile(r"\bpath\s*:\s*[\"'](/[^\"']*)[\"']", re.I), "vue/react", "page"),
    (re.compile(r"(?:parsed\.path|request\.path|self\.path|\bpath)\s*==\s*[\"'](/[^\"']*)[\"']"), "python-http", "page"),
    (re.compile(r"(?:parsed\.path|request\.path|\bpath)\.startswith\(\s*[\"'](/[^\"']+)[\"']"), "python-http", "page"),
]
SQL_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?([A-Za-z_][\w.]*)[`\"\]]?\s*\(",
    re.IGNORECASE,
)
PY_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*:", re.MULTILINE)
PY_TABLE_RE = re.compile(r"__tablename__\s*=\s*[\"']([^\"']+)[\"']")
PY_COLUMN_RE = re.compile(r"^\s{4,}([A-Za-z_]\w*)\s*=\s*(?:.*?\bColumn\b|.*?\bmapped_column\b)\(", re.MULTILINE)
JAVA_ENTITY_RE = re.compile(r"@Entity\b")
JAVA_TABLE_RE = re.compile(r"@Table\(\s*(?:name\s*=\s*)?[\"']([^\"']+)[\"']")
JAVA_CLASS_RE = re.compile(r"\bclass\s+([A-Za-z_]\w*)")
JAVA_FIELD_RE = re.compile(r"^\s*private\s+[\w<>, ?\[\]]+\s+([A-Za-z_]\w*)\s*;", re.MULTILINE)
PRISMA_MODEL_RE = re.compile(r"^model\s+([A-Za-z_]\w*)\s*\{", re.MULTILINE)
TS_ENTITY_RE = re.compile(r"@Entity\s*\(")
TS_COLUMN_RE = re.compile(r"^\s*@(?:Column|PrimaryGeneratedColumn)\b.*?([A-Za-z_]\w*)\s*[:!]", re.MULTILINE)


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:2048]:
        return None
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def _iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        if len(files) >= MAX_FILES:
            break
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if any(part in IGNORE_DIRS for part in rel.parts):
            continue
        if any(part.startswith(".") and part not in {".env.example"} for part in rel.parts):
            continue
        if path.is_file() and path.suffix.lower() in TEXT_EXTENSIONS:
            try:
                if path.stat().st_size <= MAX_FILE_BYTES:
                    files.append(path)
            except OSError:
                continue
    return sorted(files)


def _top_level_split(csv: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    in_string = False
    for ch in csv:
        if ch == "'" and (not current or current[-1] != "\\"):
            in_string = not in_string
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not in_string:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current).strip())
    return parts


def parse_sql_tables(text: str, relative: str) -> list[TableEntry]:
    tables: list[TableEntry] = []
    for match in SQL_TABLE_RE.finditer(text):
        name = match.group(1).split(".")[-1]
        open_index = text.find("(", match.start())
        if open_index < 0:
            continue
        depth = 0
        end_index = -1
        in_string = False
        for index in range(open_index, min(len(text), open_index + 50000)):
            ch = text[index]
            if ch == "'":
                in_string = not in_string
            if in_string:
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end_index = index
                    break
        if end_index < 0:
            continue
        body = text[open_index + 1 : end_index]
        columns: list[str] = []
        for part in _top_level_split(body):
            upper = part.upper()
            if upper.startswith(("PRIMARY KEY", "FOREIGN KEY", "UNIQUE", "CONSTRAINT", "CHECK", "KEY ", "INDEX ")):
                continue
            token = re.match(r"[`\"\[]?([A-Za-z_][\w]*)[`\"\]]?\s+([\w\(\)\[\], ]+)", part)
            if token:
                columns.append(token.group(1))
        ddl_start = max(0, text.rfind("\n", 0, match.start()) + 1)
        ddl = text[ddl_start : end_index + 1].strip() + ";"
        tables.append(TableEntry(name=name, file=relative, columns=columns, ddl=ddl))
    return tables


class SourceIndexer:
    def __init__(self, root: Path, *, project_name: str = "") -> None:
        self.root = root.resolve()
        self.project_name = project_name or self.root.name
        self._texts: dict[str, str] = {}
        self._text_bytes = 0

    def build(self) -> SourceIndex:
        files: list[FileEntry] = []
        routes: list[RouteEntry] = []
        entities: list[EntityEntry] = []
        tables: list[TableEntry] = []
        warnings: list[str] = []
        frameworks: set[str] = set()
        tree: set[str] = set()
        language_bytes: Counter[str] = Counter()

        for path in _iter_files(self.root):
            relative = path.relative_to(self.root).as_posix()
            language = TEXT_EXTENSIONS.get(path.suffix.lower(), "")
            try:
                size = path.stat().st_size
                text = _read_text(path)
            except OSError:
                continue
            files.append(
                FileEntry(
                    path=relative,
                    language=language,
                    bytes=size,
                    lines=(text or "").count("\n") + 1,
                )
            )
            language_bytes[language] += size
            parts = Path(relative).parts
            for index in range(1, len(parts)):
                tree.add("/".join(parts[:index]))
            tree.add(relative)
            if text is None:
                continue
            if self._text_bytes < MAX_TEXT_CACHE_BYTES:
                self._texts[relative] = text
                self._text_bytes += len(text.encode("utf-8", errors="ignore"))

            lower = text[:20000].lower()
            for marker, name in (
                ("fastapi", "FastAPI"), ("flask", "Flask"), ("django", "Django"),
                ("express", "Express"), ("@nestjs", "NestJS"), ("springframework", "Spring"),
                ("react", "React"), ("vue", "Vue"), ("prisma", "Prisma"),
                ("sqlalchemy", "SQLAlchemy"),
            ):
                if marker in lower:
                    frameworks.add(name)
            routes.extend(self._extract_routes(relative, language, text))
            entities.extend(self._extract_entities(relative, language, text))
            if language == "sql":
                tables.extend(parse_sql_tables(text, relative))

        # de-duplicate while preserving order
        seen: set[tuple[str, str, str, int]] = set()
        unique_routes: list[RouteEntry] = []
        for route in routes:
            key = (route.method, route.path, route.file, route.line)
            if key not in seen:
                seen.add(key)
                unique_routes.append(route)
        seen_entities: set[tuple[str, str]] = set()
        unique_entities: list[EntityEntry] = []
        for entity in entities:
            key = (entity.name, entity.file)
            if key not in seen_entities:
                seen_entities.add(key)
                unique_entities.append(entity)
        seen_tables: set[tuple[str, str]] = set()
        unique_tables: list[TableEntry] = []
        for table in tables:
            key = (table.name, table.file)
            if key not in seen_tables:
                seen_tables.add(key)
                unique_tables.append(table)
        if not unique_routes:
            warnings.append("未识别到路由；可在 operation_path.yaml 中手工提供操作路径。")
        if not unique_tables:
            warnings.append("源码中未发现 .sql DDL；阶段 2 将以真实数据库内省结果为准。")

        tree_list = sorted(tree)[:500]
        return SourceIndex(
            project_root=str(self.root),
            project_name=self.project_name,
            generated_at=utc_now_iso(),
            files=files[:MAX_FILES],
            routes=unique_routes[:500],
            entities=unique_entities[:200],
            tables=unique_tables[:200],
            frameworks=sorted(frameworks),
            tree=tree_list,
            stats={
                "file_count": len(files),
                "source_file_count": sum(1 for f in files if f.language not in {"yaml", "json", "markdown", "sql"}),
                "route_count": len(unique_routes),
                "entity_count": len(unique_entities),
                "table_count": len(unique_tables),
                "total_bytes": sum(f.bytes for f in files),
                "by_language": dict(language_bytes.most_common(20)),
            },
            warnings=warnings,
        )

    def _extract_routes(self, relative: str, language: str, text: str) -> list[RouteEntry]:
        if language not in {"python", "javascript", "typescript", "tsx", "jsx", "vue", "svelte", "java", "kotlin"}:
            return []
        found: list[RouteEntry] = []
        lines = text.splitlines()
        for pattern, family, kind in ROUTE_PATTERNS:
            if family == "python" and language != "python":
                continue
            if family == "python-http" and language != "python":
                continue
            if family == "node" and language not in {"javascript", "typescript", "tsx", "jsx"}:
                continue
            if family == "spring" and language not in {"java", "kotlin"}:
                continue
            if family in {"react", "vue/react"} and language not in {"javascript", "typescript", "tsx", "jsx", "vue"}:
                if family == "react":
                    continue
            for match in pattern.finditer(text):
                if family == "python":
                    _framework, method, path = match.group(1), match.group(2).upper(), match.group(3)
                    methods = [method]
                    if method == "ROUTE":
                        window = text[match.start() : match.start() + 500]
                        methods_match = re.search(r"methods\s*=\s*\[([^\]]*)\]", window)
                        if methods_match:
                            methods = [m.strip(" '\"").upper() for m in methods_match.group(1).split(",") if m.strip(" '\"")]
                        else:
                            methods = ["GET"]
                elif family == "node":
                    method, path = match.group(1).upper(), match.group(2)
                    methods = [method.upper() if method != "all" else "GET"]
                elif family == "spring":
                    mapping, path = match.group(1).upper(), match.group(2)
                    methods = [{"REQUEST": "GET"}.get(mapping, mapping)]
                elif family == "python-http":
                    path = match.group(1)
                    methods = ["GET"]
                    kind = "api" if path.startswith("/api/") else "page"
                else:
                    path = match.group(1) if family == "react" else match.group(1)
                    methods = ["GET"]
                if not path.startswith("/"):
                    continue
                if path in {"/health", "/favicon.ico"} or path.startswith("/static/"):
                    continue
                line = text.count("\n", 0, match.start()) + 1
                handler = ""
                summary = ""
                for candidate in lines[line - 1 : line + 4]:
                    if "def " in candidate or "function " in candidate or "public " in candidate:
                        handler = one_line(candidate.strip(), 160)
                        break
                found.append(
                    RouteEntry(
                        method=methods[0],
                        path=path[:300],
                        file=relative,
                        line=line,
                        framework=family,
                        handler=handler,
                        kind=kind,
                        summary=summary,
                    )
                )
        return found

    def _extract_entities(self, relative: str, language: str, text: str) -> list[EntityEntry]:
        entities: list[EntityEntry] = []
        if language == "python":
            for match in PY_CLASS_RE.finditer(text):
                window = text[match.start() : match.start() + 6000]
                table_match = PY_TABLE_RE.search(window)
                if not table_match:
                    continue
                fields = PY_COLUMN_RE.findall(window)
                entities.append(
                    EntityEntry(
                        name=match.group(1),
                        table=table_match.group(1),
                        file=relative,
                        line=text.count("\n", 0, match.start()) + 1,
                        fields=fields[:40],
                        framework="sqlalchemy",
                    )
                )
        elif language in {"java", "kotlin"}:
            for match in JAVA_ENTITY_RE.finditer(text):
                window = text[match.start() : match.start() + 8000]
                table_match = JAVA_TABLE_RE.search(window)
                class_match = JAVA_CLASS_RE.search(window)
                if not class_match:
                    continue
                entities.append(
                    EntityEntry(
                        name=class_match.group(1),
                        table=table_match.group(1) if table_match else class_match.group(1).lower(),
                        file=relative,
                        line=text.count("\n", 0, match.start()) + 1,
                        fields=JAVA_FIELD_RE.findall(window)[:40],
                        framework="jpa",
                    )
                )
        elif language == "prisma":
            for match in PRISMA_MODEL_RE.finditer(text):
                start = match.end()
                end = text.find("}", start)
                block = text[start:end] if end > 0 else ""
                fields = []
                for line in block.splitlines():
                    token = re.match(r"\s*(\w+)\s+\w+", line)
                    if token and token.group(1) not in {"@@index", "@@unique", "@@map"}:
                        fields.append(token.group(1))
                entities.append(
                    EntityEntry(
                        name=match.group(1),
                        table=match.group(1),
                        file=relative,
                        line=text.count("\n", 0, match.start()) + 1,
                        fields=fields[:40],
                        framework="prisma",
                    )
                )
        elif language in {"typescript", "javascript"}:
            for match in TS_ENTITY_RE.finditer(text):
                window = text[match.start() : match.start() + 6000]
                class_match = re.search(r"class\s+([A-Za-z_]\w*)", window)
                fields = re.findall(r"^\s*@Column[^\n]*\n\s*([A-Za-z_]\w*)\s*[:!]", window, re.MULTILINE)
                if class_match:
                    entities.append(
                        EntityEntry(
                            name=class_match.group(1),
                            table=class_match.group(1).lower(),
                            file=relative,
                            line=text.count("\n", 0, match.start()) + 1,
                            fields=fields[:40],
                            framework="typeorm",
                        )
                    )
        return entities

    # ------------------------------------------------------------------ retrieval
    def search_snippets(self, keywords: list[str], *, max_chars: int = 8000, radius: int = 2) -> str:
        terms = [term.lower() for term in keywords if len(term) >= 2]
        if not terms:
            return ""
        matches: list[tuple[int, str, int, str]] = []
        for relative, text in self._texts.items():
            lower = text.lower()
            for term in terms:
                start = 0
                while True:
                    index = lower.find(term, start)
                    if index < 0:
                        break
                    line_no = text.count("\n", 0, index) + 1
                    lines = text.splitlines()
                    snippet_lines = lines[max(0, line_no - 1 - radius) : line_no + radius]
                    snippet = "\n".join(snippet_lines)
                    score = lower.count(term)
                    matches.append((score, relative, line_no, snippet))
                    start = index + len(term)
                    if len(matches) > 200:
                        break
            if len(matches) > 200:
                break
        matches.sort(key=lambda item: (-item[0], item[1], item[2]))
        chunks: list[str] = []
        used = 0
        for _, relative, line_no, snippet in matches[:30]:
            block = f"### {relative}:{line_no}\n```\n{snippet}\n```"
            if used + len(block) > max_chars:
                break
            chunks.append(block)
            used += len(block)
        return "\n\n".join(chunks)


def source_index_markdown(index: SourceIndex) -> str:
    lines = [
        f"# 源码结构索引：{index.project_name}",
        "",
        f"- 根目录：`{index.project_root}`",
        f"- 文件数：{index.stats.get('file_count', 0)}",
        f"- 路由数：{index.stats.get('route_count', 0)}",
        f"- 实体数：{index.stats.get('entity_count', 0)}",
        f"- 源码表数：{index.stats.get('table_count', 0)}",
        f"- 识别框架：{', '.join(index.frameworks) or '未识别'}",
        "",
        "## 路由 / 页面",
        "",
    ]
    if index.routes:
        lines.append("| 方法 | 路径 | 类型 | 文件 |")
        lines.append("| --- | --- | --- | --- |")
        for route in index.routes[:200]:
            lines.append(f"| {route.method} | `{route.path}` | {route.kind} | {route.file}:{route.line} |")
    else:
        lines.append("未识别到路由。")
    lines.extend(["", "## 实体与数据表", ""])
    for entity in index.entities[:100]:
        lines.append(f"- `{entity.name}` → `{entity.table}`（{entity.file}）")
    for table in index.tables[:100]:
        lines.append(f"- SQL 表 `{table.name}`（{table.file}）：{', '.join(table.columns[:15])}")
    if index.warnings:
        lines.extend(["", "## 提示", ""])
        lines.extend(f"- {warning}" for warning in index.warnings)
    return "\n".join(lines)
