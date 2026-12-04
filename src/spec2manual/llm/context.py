"""Context budget helpers: never dump a whole repository into a prompt."""

from __future__ import annotations

from dataclasses import dataclass

from spec2manual.utils import clip_text, one_line


def clip(text: str, limit: int) -> str:
    return clip_text(text or "", max(0, limit), head_ratio=0.72)


@dataclass
class ContextBudget:
    total_chars: int

    def __post_init__(self) -> None:
        self._used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.total_chars - self._used)

    def take(self, text: str, *, cap: int | None = None, label: str = "") -> str:
        allowance = min(self.remaining, cap if cap is not None else self.remaining)
        if allowance <= 0:
            return ""
        clipped = clip(text, allowance)
        self._used += len(clipped)
        return clipped

    def summarize_rows(self, rows: list[dict], *, max_rows: int = 30, max_chars: int = 3000) -> str:
        lines: list[str] = []
        for row in rows[:max_rows]:
            lines.append(" | ".join(f"{k}={one_line(str(v))}" for k, v in row.items()))
        return self.take("\n".join(lines), cap=max_chars)
