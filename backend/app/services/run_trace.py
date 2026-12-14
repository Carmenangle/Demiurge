"""Agent 单轮结构化追踪：UTF-8 JSONL、turn_id 关联、大小轮转、密钥脱敏。"""
from __future__ import annotations

import json
import re
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from app.config import DATA_DIR
from app.services.secret_fields import SECRET_KEYS as _SECRET_FIELD_KEYS

import logging

_LOG = logging.getLogger("uvicorn.error")

TRACE_DIR = DATA_DIR / "logs"
TRACE_FILE = TRACE_DIR / "agent-trace.jsonl"
MAX_BYTES = int(os.environ.get("LAF_AGENT_TRACE_MAX_BYTES", 10 * 1024 * 1024))
BACKUPS = int(os.environ.get("LAF_AGENT_TRACE_BACKUPS", 5))
ENABLED = os.environ.get("LAF_AGENT_TRACE", "1").strip().lower() not in {"0", "false", "off"}

_LOCK = threading.Lock()


def _norm_key(key: str) -> str:
    """键名归一化：小写并去掉 `-`/`_`/空格，让 camelCase / snake_case / kebab-case 一视同仁。

    旧实现只做 `lower().replace("-", "_")` 后精确比对 snake_case 集合 ⇒ 请求体里的
    `hfToken`、`civitaiToken` 这类 camelCase 压根命中不了（审计 P3-4 的埋雷点）。
    """
    return re.sub(r"[-_\s]", "", (key or "").lower())


# 显式密钥字段（单一属主＝`secret_fields.SECRET_KEYS`，九字段 camelCase）：这里不另抄一份。
_SECRET_KEYS = {_norm_key(k) for k in _SECRET_FIELD_KEYS}
# 通配后缀（2026-11-29 审计 R4 P3-4）：显式清单只盖已知字段，而密钥字段会随着新接入的
# 供应商继续长（hfToken/civitaiToken/smitheryKey/pixivRefreshToken/danbooruApiKey 都是这么来的）。
# 按归一化后的**词尾**兜住这一类，新写的 `xxxAuthToken` / `yyyApiKey` 不必再回来登记。
# 注意只匹配词尾而不是子串：`tokenBudget` / `keyPoints` / `monkey` 不会误伤。
_SECRET_KEY_SUFFIXES = ("token", "apikey", "secret", "password", "credential", "credentialskey")


def _is_secret_key(key: str) -> bool:
    norm = _norm_key(key)
    if not norm:
        return False
    if norm in _SECRET_KEYS:
        return True
    return any(norm.endswith(suffix) for suffix in _SECRET_KEY_SUFFIXES)


# 字符串形态的令牌模式（值里没有键名可依，只能按取值特征兜）：
# - `sk-` OpenAI/Anthropic 系、`hf_` HuggingFace；
# - `eyJ` 开头的 JWT（base64 头 `{"` 的特征前缀）。
_SK_RE = re.compile(r"sk-[A-Za-z0-9_\-]{12,}")
_HF_RE = re.compile(r"hf_[A-Za-z0-9]{16,}")
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")


def _redact(value: Any, key: str = "") -> Any:
    if _is_secret_key(key):
        return "***"
    if isinstance(value, Mapping):
        return {str(k): _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    if isinstance(value, str) and value.startswith("data:image/"):
        return f"[image-data-uri {len(value)} chars]"
    if isinstance(value, str) and value:
        # 三段替换各自独立：一条值里可能同时混着两种令牌，命中任何一段都要盖住。
        if _SK_RE.search(value):
            value = _SK_RE.sub("[sk-redacted]", value)
        if _HF_RE.search(value):
            value = _HF_RE.sub("[hf-redacted]", value)
        if _JWT_RE.search(value):
            value = _JWT_RE.sub("[jwt-redacted]", value)
        return value
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _ctx_value(ctx: Any, key: str, default: str = "") -> str:
    if hasattr(ctx, "get"):
        return str(ctx.get(key, default) or default)
    return str(getattr(ctx, key, default) or default)


def _rotate(path: Path) -> None:
    if MAX_BYTES <= 0 or not path.is_file() or path.stat().st_size < MAX_BYTES:
        return
    if BACKUPS <= 0:
        path.unlink(missing_ok=True)
        return
    oldest = path.with_name(f"{path.name}.{BACKUPS}")
    oldest.unlink(missing_ok=True)
    for idx in range(BACKUPS - 1, 0, -1):
        src = path.with_name(f"{path.name}.{idx}")
        if src.exists():
            src.replace(path.with_name(f"{path.name}.{idx + 1}"))
    path.replace(path.with_name(f"{path.name}.1"))


def emit(ctx: Any, event: str, /, **data: Any) -> None:
    """追加一条结构化事件；追踪失败绝不阻断主流程。"""
    if not ENABLED:
        return
    try:
        record = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "turn_id": _ctx_value(ctx, "turn_id"),
            "thread_id": _ctx_value(ctx, "thread_id"),
            "repo_id": _ctx_value(ctx, "repo_id") or _ctx_value(ctx, "thread_id"),
            "event": event,
            "data": _redact(data),
        }
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _LOCK:
            TRACE_FILE.parent.mkdir(parents=True, exist_ok=True)
            _rotate(TRACE_FILE)
            with TRACE_FILE.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line)
    except Exception as exc:
        _LOG.debug("run_trace::emit 兜底异常: %s", exc)
        return


def read_recent(repo_id: str, *, turn_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """读取当前 Trace 中指定作品的最近事件；不跨作品，不返回损坏行。"""
    wanted_repo = (repo_id or "").strip()
    if not wanted_repo or not TRACE_FILE.is_file():
        return []
    cap = max(1, min(int(limit), 200))
    try:
        lines = TRACE_FILE.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    records: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("repo_id") != wanted_repo:
            continue
        if turn_id and record.get("turn_id") != turn_id:
            continue
        records.append(record)
        if len(records) >= cap:
            break
    records.reverse()
    return records
