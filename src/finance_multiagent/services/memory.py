"""Workspace-volume memory files. No table; Leader-only writes."""

import hashlib
import json
import os
import time
from pathlib import Path

from ..core.domain import DomainError
from ..core.ids import encode_id

LOCK_WAIT = 5
BUDGETS = {"user": 24000, "workspace": 24000, "agent_md": 10000, "thread": 16000}
FILES = {"user": "memory.md", "workspace": "memory.md", "agent_md": "agent.md", "thread": "scratchpad.md"}
PROMOTE = {("thread", "agent_md"), ("agent_md", "workspace")}


class _Lock:
    def __init__(self, target: Path):
        self.path = Path(str(target) + ".lock")
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+b")
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                _acquire(self.handle)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    self.handle.close()
                    self.handle = None
                    raise DomainError("memory_busy", "记忆文件正被写入")
                time.sleep(0.05)

    def __exit__(self, *_exc):
        if self.handle is None:
            return
        try:
            _release(self.handle)
        finally:
            self.handle.close()
            self.handle = None


def _lock(target: Path):
    return _Lock(target)


def _acquire(handle):
    handle.seek(0)
    if handle.read(1) == b"":
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release(handle):
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def path_for(root, scope, thread_id=None):
    if scope not in FILES:
        raise DomainError("invalid_argument", "未知记忆作用域")
    if scope == "thread":
        if thread_id is None:
            raise DomainError("invalid_argument", "thread 作用域需要线程")
        return Path(root) / "threads" / encode_id("th", thread_id) / FILES[scope]
    return Path(root) / FILES[scope]


def _meta_path(target: Path):
    return target.with_name(target.name + ".meta.json")


def _load(target: Path):
    if not target.exists():
        return {"version": 0, "sha256": hashlib.sha256(b"").hexdigest(), "content": ""}
    content = target.read_text(encoding="utf-8")
    meta = {}
    extra = _meta_path(target)
    if extra.exists():
        meta = json.loads(extra.read_text(encoding="utf-8"))
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {"version": int(meta.get("version") or 0), "sha256": digest, "content": content}


def _store(target: Path, content: str, version: int):
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode("utf-8")
    target.write_text(content, encoding="utf-8")
    _meta_path(target).write_text(
        json.dumps({"version": version, "sha256": hashlib.sha256(encoded).hexdigest()}, ensure_ascii=False),
        encoding="utf-8",
    )


def read(*, root, scope, thread_id=None):
    target = path_for(root, scope, thread_id)
    with _lock(target):
        row = _load(target)
    return {"scope": "workspace" if scope == "user" else scope, "path": str(target), **row}


def write(*, root, scope, content, mode="append", expected_version=None, thread_id=None):
    if not isinstance(content, str) or not content:
        raise DomainError("invalid_argument", "记忆内容不能为空")
    if mode not in {"append", "replace"}:
        raise DomainError("invalid_argument", "写入模式无效")
    if mode == "replace" and expected_version is None:
        raise DomainError("invalid_argument", "替换必须提供 expected_version")
    target = path_for(root, scope, thread_id)
    budget = BUDGETS[scope]
    with _lock(target):
        current = _load(target)
        if mode == "replace" and current["version"] != expected_version:
            raise DomainError("conflict", "记忆版本已变化", {"version": current["version"]})
        text = content if mode == "replace" else (current["content"] + ("\n" if current["content"] else "") + content)
        if len(text) > budget:
            raise DomainError("budget_exceeded", "记忆超出写入预算", {"limit": budget})
        version = current["version"] + 1
        _store(target, text, version)
        return {"scope": "workspace" if scope == "user" else scope, "version": version, "path": str(target)}


def search(*, root, query, thread_id=None):
    if not isinstance(query, str) or not query.strip():
        raise DomainError("invalid_argument", "搜索词不能为空")
    needle = query.strip()
    hits = []
    scopes = [("workspace", None), ("agent_md", None)]
    if thread_id is not None:
        scopes.append(("thread", thread_id))
    for scope, ident in scopes:
        row = read(root=root, scope=scope, thread_id=ident)
        if needle in row["content"]:
            hits.append({"scope": row["scope"], "version": row["version"], "excerpt": _excerpt(row["content"], needle)})
    return hits


def promote(*, root, source, target, summary, thread_id=None):
    if not isinstance(summary, str) or not summary.strip():
        raise DomainError("invalid_argument", "晋升必须填写 summary")
    pair = ("workspace" if source == "user" else source, "workspace" if target == "user" else target)
    if pair not in PROMOTE:
        raise DomainError("forbidden", "只允许 thread→agent_md 与 agent_md→workspace")
    source_row = read(root=root, scope=source, thread_id=thread_id)
    block = f"## {summary.strip()}\n{source_row['content']}".strip()
    return write(root=root, scope=target, content=block, thread_id=thread_id)


def index(*, root, thread_id=None):
    rows = [
        read(root=root, scope="workspace"),
        read(root=root, scope="agent_md"),
    ]
    if thread_id is not None:
        rows.append(read(root=root, scope="thread", thread_id=thread_id))
    return [
        {
            "scope": row["scope"],
            "version": row["version"],
            "sha256": row["sha256"],
            "chars": len(row["content"]),
            "preview": row["content"][:200],
        }
        for row in rows
        if row["content"]
    ]


def _excerpt(content, needle):
    index = content.find(needle)
    start = max(0, index - 40)
    return content[start : start + 160]


def workspace_root(session, workspace_id):
    from finance_multiagent.db.models import Workspace
    from finance_multiagent.services.workspace_roots import default_volume_path
    from finance_multiagent.services.workspaces import policy_from_env

    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        raise DomainError("not_found", "工作区不存在")
    private = Path(default_volume_path(policy_from_env(), workspace.id))
    if workspace.root_path:
        # Legacy bindings still read their original memory and scratchpads.
        return str(private / "bound-memory") if workspace.bound_memory_private else workspace.root_path
    return str(private)


def leader_tools(turn):
    import json

    from finance_multiagent.agent.runtime import ToolCall
    from finance_multiagent.db.session import session_factory

    workspace_id = turn.workspace_id
    thread_id = turn.thread_id
    scopes = {"type": "string", "enum": ["user", "workspace", "agent_md", "thread"]}

    token = getattr(turn, "lease_token", None)

    def with_root(fn):
        def invoke(args):
            with session_factory()() as session:
                if token is not None:
                    from finance_multiagent.services.turn_queue import guard_write

                    guard_write(session, turn, token)
                return json.dumps(fn(workspace_root(session, workspace_id), args or {}), ensure_ascii=False)

        return invoke

    return [
        ToolCall(
            "memory_read",
            "读取工作区记忆",
            {"type": "object", "properties": {"scope": scopes}},
            with_root(lambda root, args: read(root=root, scope=args.get("scope") or "workspace", thread_id=thread_id)),
        ),
        ToolCall(
            "memory_write",
            "写入工作区记忆。默认追加，替换必须带 expected_version",
            {
                "type": "object",
                "properties": {
                    "scope": scopes,
                    "content": {"type": "string"},
                    "mode": {"type": "string", "enum": ["append", "replace"]},
                    "expected_version": {"type": "integer"},
                },
                "required": ["content"],
            },
            with_root(
                lambda root, args: write(
                    root=root,
                    scope=args.get("scope") or "workspace",
                    content=args.get("content") or "",
                    mode=args.get("mode") or "append",
                    expected_version=args.get("expected_version"),
                    thread_id=thread_id,
                )
            ),
        ),
        ToolCall(
            "memory_search",
            "在记忆文件中做子串搜索，不写入知识库",
            {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            with_root(lambda root, args: search(root=root, query=args.get("query") or "", thread_id=thread_id)),
        ),
        ToolCall(
            "memory_promote",
            "将记忆晋升到更高作用域，summary 必填",
            {
                "type": "object",
                "properties": {"source": scopes, "target": scopes, "summary": {"type": "string"}},
                "required": ["source", "target", "summary"],
            },
            with_root(
                lambda root, args: promote(
                    root=root,
                    source=args.get("source"),
                    target=args.get("target"),
                    summary=args.get("summary") or "",
                    thread_id=thread_id,
                )
            ),
        ),
    ]
