"""Lightweight source/PRD index models (no full AST, no source dumping)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RouteEntry(BaseModel):
    method: str = "GET"
    path: str
    file: str
    line: int = 0
    framework: str = ""
    handler: str = ""
    kind: str = "api"  # api | page
    summary: str = ""


class EntityEntry(BaseModel):
    name: str
    table: str = ""
    file: str
    line: int = 0
    fields: list[str] = Field(default_factory=list)
    framework: str = ""


class TableEntry(BaseModel):
    name: str
    file: str = ""
    columns: list[str] = Field(default_factory=list)
    ddl: str = ""


class FileEntry(BaseModel):
    path: str
    language: str = ""
    bytes: int = 0
    lines: int = 0


class SourceIndex(BaseModel):
    project_root: str
    project_name: str = ""
    generated_at: str = ""
    files: list[FileEntry] = Field(default_factory=list)
    routes: list[RouteEntry] = Field(default_factory=list)
    entities: list[EntityEntry] = Field(default_factory=list)
    tables: list[TableEntry] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    tree: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    def route_summary(self, *, limit: int = 120) -> str:
        lines = []
        for route in self.routes[:limit]:
            lines.append(f"- {route.method} {route.path}  [{route.kind}]  {route.file}:{route.line}")
        return "\n".join(lines)

    def table_summary(self, *, limit: int = 80) -> str:
        return "\n".join(
            f"- {table.name}: {', '.join(table.columns[:12])}" for table in self.tables[:limit]
        )

    def public_summary(self) -> dict[str, Any]:
        return {
            "project_root": self.project_root,
            "project_name": self.project_name,
            "stats": self.stats,
            "frameworks": self.frameworks,
            "routes": [route.model_dump() for route in self.routes[:200]],
            "entities": [entity.model_dump() for entity in self.entities[:100]],
            "tables": [table.model_dump() for table in self.tables[:100]],
            "tree": self.tree[:300],
            "warnings": self.warnings,
        }


class PrdFeature(BaseModel):
    id: str
    title: str
    description: str = ""
    acceptance: list[str] = Field(default_factory=list)
    actors: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    source_section: str = ""


class PrdField(BaseModel):
    name: str
    rule: str = ""
    required: bool = False


class PrdDocument(BaseModel):
    title: str
    path: str
    background: str = ""
    actors: list[str] = Field(default_factory=list)
    features: list[PrdFeature] = Field(default_factory=list)
    field_rules: list[PrdField] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    non_functional: list[str] = Field(default_factory=list)
    raw_excerpt: str = ""
    sections: list[dict[str, str]] = Field(default_factory=list)
    tables: list[dict[str, Any]] = Field(default_factory=list)

    def feature_summary(self, *, limit: int = 40) -> str:
        lines = []
        for feature in self.features[:limit]:
            lines.append(f"- [{feature.id}] {feature.title}: {feature.description[:160]}")
        return "\n".join(lines)

    def public_summary(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "path": self.path,
            "background": self.background[:2000],
            "actors": self.actors,
            "features": [feature.model_dump() for feature in self.features],
            "field_rules": [field.model_dump() for field in self.field_rules],
            "acceptance": self.acceptance,
            "non_functional": self.non_functional,
        }


class AlignmentFeature(BaseModel):
    feature_id: str
    feature: str
    routes: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)
    coverage: str = "partial"
    notes: str = ""


class AlignmentResult(BaseModel):
    project: str
    generated_at: str = ""
    prd: dict[str, Any] = Field(default_factory=dict)
    source: dict[str, Any] = Field(default_factory=dict)
    matrix: list[AlignmentFeature] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    test_data_dependencies: list[dict[str, Any]] = Field(default_factory=list)
    operation_path_generated: bool = False

    def coverage_ratio(self) -> float:
        if not self.matrix:
            return 0.0
        covered = sum(1 for item in self.matrix if item.coverage == "covered")
        return covered / len(self.matrix)
