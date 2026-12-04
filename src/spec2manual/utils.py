"""Small, dependency-light helpers shared by all modules."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

JSONValue = Any


# --------------------------------------------------------------------------- time
def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec="seconds")


def local_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def local_now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# --------------------------------------------------------------------------- files
def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent, default=str) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_file(src: Path, dst: Path) -> Path:
    import shutil

    ensure_dir(dst.parent)
    shutil.copy2(src, dst)
    return dst


def safe_filename(value: str, *, max_length: int = 80) -> str:
    value = unicodedata.normalize("NFKC", value).strip()
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
    value = re.sub(r"\s+", "_", value)
    value = value.strip("._ ")
    return (value or "untitled")[:max_length]


def slugify(value: str, *, max_length: int = 48) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = value.encode("ascii", "ignore").decode("ascii").lower()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    if not value:
        value = local_stamp().lower()
    return value[:max_length].strip("-") or "run"


# --------------------------------------------------------------------------- text
def clip_text(text: str, limit: int, *, head_ratio: float = 0.7, marker: str | None = None) -> str:
    """Clip long text while retaining head and tail (useful for logs/context)."""
    if limit <= 0 or len(text) <= limit:
        return text
    marker = marker or f"\n… [已裁剪 {len(text) - limit} 字符] …\n"
    remaining = max(0, limit - len(marker))
    head = int(remaining * head_ratio)
    tail = remaining - head
    return text[:head] + marker + (text[-tail:] if tail else "")


def one_line(text: str, limit: int = 240) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return clip_text(text, limit, head_ratio=0.9, marker="…")


def strip_code_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def extract_balanced_json(text: str) -> str | None:
    """Return the first balanced JSON object/array embedded in text."""
    text = strip_code_fence(text)
    decoder = json.JSONDecoder()
    for start, ch in enumerate(text):
        if ch not in "{[":
            continue
        try:
            _, end = decoder.raw_decode(text[start:])
            return text[start : start + end]
        except json.JSONDecodeError:
            continue
    return None


def render_template(value: Any, context: dict[str, Any]) -> Any:
    """Resolve ``{{ dotted.path }}`` placeholders without eval/Jinja code execution.

    A string that is exactly one placeholder keeps the original type. Mixed strings
    are interpolated. Unknown paths raise ``KeyError`` with a readable name.
    """
    if isinstance(value, dict):
        return {k: render_template(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [render_template(v, context) for v in value]
    if not isinstance(value, str) or "{{" not in value:
        return value
    pattern = re.compile(r"\{\{\s*([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)\s*\}\}")
    whole = pattern.fullmatch(value.strip())
    if whole:
        return resolve_path(whole.group(1), context)

    def _replace(match: re.Match[str]) -> str:
        resolved = resolve_path(match.group(1), context)
        return "" if resolved is None else str(resolved)

    # Templates are re-rendered once if they themselves contain placeholders.
    rendered = pattern.sub(_replace, value)
    if rendered != value and "{{" in rendered:
        return render_template(rendered, context)
    return rendered


def resolve_path(path: str, context: dict[str, Any]) -> Any:
    current: Any = context
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            available = ", ".join(sorted(context)[:20])
            raise KeyError(f"模板变量 {path!r} 不存在（可用顶层变量：{available}）")
    return current


# --------------------------------------------------------------------------- process / net
def find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def port_is_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_http(
    url: str,
    *,
    timeout_s: float = 30.0,
    interval_s: float = 0.4,
    should_stop: callable | None = None,
) -> bool:
    import httpx

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if should_stop and should_stop():
            return False
        try:
            response = httpx.get(url, timeout=2.0, follow_redirects=True)
            if response.status_code < 500:
                return True
        except Exception:
            pass
        time.sleep(interval_s)
    return False


def kill_process_tree(pid: int, *, timeout_s: float = 5.0) -> None:
    """Best-effort child-process cleanup, Windows included."""
    if pid <= 0:
        return
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_s,
                check=False,
            )
    else:
        with contextlib.suppress(Exception):
            os.killpg(os.getpgid(pid), 15)
            time.sleep(0.5)
            os.killpg(os.getpgid(pid), 9)


def default_subprocess_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW if os.environ.get("SPEC2MANUAL_HEADLESS", "1") != "0" else 0
    return kwargs


# --------------------------------------------------------------------------- misc
def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def redact(value: Any, *, extra_keys: set[str] | None = None) -> Any:
    sensitive = {
        "api_key",
        "api_keys",
        "apikey",
        "token",
        "password",
        "secret",
        "authorization",
        "cookie",
        "authToken",
    }
    if extra_keys:
        sensitive |= extra_keys
    if isinstance(value, dict):
        return {
            k: ("***" if k.lower() in {s.lower() for s in sensitive} and v else redact(v, extra_keys=extra_keys))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v, extra_keys=extra_keys) for v in value]
    return value


def human_duration(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest}s"


@contextlib.contextmanager
def timed(logger: Any = None, label: str = "") -> Iterator[dict[str, Any]]:
    started = time.monotonic()
    box: dict[str, Any] = {}
    try:
        yield box
    finally:
        elapsed = time.monotonic() - started
        box["elapsed_s"] = elapsed
        if logger:
            logger.debug("%s 用时 %s", label, human_duration(elapsed))


def is_windows() -> bool:
    return sys.platform == "win32"
