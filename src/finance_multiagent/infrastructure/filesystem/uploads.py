import hashlib
import mimetypes
from pathlib import Path, PurePosixPath

ALLOWED = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
ALIASES = {
    "text/x-markdown": "text/markdown",
    "application/csv": "text/csv",
    "image/jpg": "image/jpeg",
}
PREVIEWABLE = {"text/plain", "text/markdown", "text/csv"}
MAX_BYTES = 200 * 1024 * 1024
PREVIEW_CHARS = 8000


def normalize_relpath(path, filename):
    raw = (path or filename or "").replace("\\", "/").strip()
    if not raw:
        raise ValueError("path")
    candidate = PurePosixPath(raw)
    if candidate.is_absolute() or ".." in candidate.parts or candidate.as_posix().startswith("./../"):
        raise ValueError("path")
    relative = candidate.as_posix().lstrip("/")
    if not relative or relative == ".":
        raise ValueError("path")
    if path in (None, ""):
        return "memos/" + PurePosixPath(filename).name
    return relative


def allowed_upload(filename, content_type):
    suffix = Path(filename or "").suffix.lower()
    expected = ALLOWED.get(suffix)
    if expected is None:
        raise ValueError("unsupported")
    declared = ALIASES.get((content_type or "").split(";")[0].strip().lower(), (content_type or "").split(";")[0].strip().lower())
    if declared and declared not in {"application/octet-stream", ""} and declared != expected:
        guessed, _ = mimetypes.guess_type(filename)
        if declared != guessed:
            raise ValueError("unsupported")
    return expected, suffix


def preview_text(mime, payload):
    if mime not in PREVIEWABLE:
        return None
    text = payload.decode("utf-8", errors="replace").replace("\x00", "")
    truncated = len(text) > PREVIEW_CHARS
    return text[:PREVIEW_CHARS], truncated


def bounded_text(stream, limit):
    """Decode UTF-8 incrementally, retaining at most limit visible characters."""
    import codecs

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    parts, size = [], 0
    while True:
        chunk = stream.read(8192)
        text = decoder.decode(chunk, final=not chunk).replace("\x00", "")
        if text and size < limit:
            parts.append(text[:limit - size])
        size += len(text)
        if size > limit or not chunk:
            return "".join(parts), size > limit


def preview_prefix(mime, stream):
    if mime not in PREVIEWABLE:
        return None
    try:
        return bounded_text(stream, PREVIEW_CHARS)
    finally:
        stream.seek(0)


def checked_upload_path(uri, file_id, workspace_id, policy):
    """Accept registered upload paths only within this volume or an allowed bind mount."""
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.infrastructure.filesystem.workspace import HostFS

    path = Path(uri)
    local = Path(policy.data_root) / str(workspace_id)
    roots = [Path(item) for item in policy.bind_roots if path.is_relative_to(Path(item))]
    if (not path.is_absolute() or path != path.resolve() or path.name != str(file_id)
            or path.parent.name != ".store" or path.parent.parent.name != "memos"):
        raise DomainError("input_fingerprint_mismatch", "上传副本路径与登记不一致")
    root = path.parent.parent.parent
    if root != local:
        if not roots:
            raise DomainError("input_fingerprint_mismatch", "上传副本位于管理范围外")
        if root.name.startswith(".fma-") and root.name != ".fma-" + str(workspace_id):
            raise DomainError("input_fingerprint_mismatch", "上传副本属于其他工作区")
        if not any(str(item) in HostFS().mount_points() for item in roots):
            raise DomainError("cleanup_unavailable", "绑定卷未挂载")
    return path


def verify_upload(path, expected):
    from finance_multiagent.shared.errors import DomainError

    if path.is_symlink() or not path.is_file():
        raise DomainError("input_fingerprint_mismatch", "缺少已登记的上传副本")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise DomainError("input_fingerprint_mismatch", "上传副本哈希与登记不一致")


class FileStore:
    def uri_for(self, root, file_id):
        return Path(root) / "memos" / ".store" / str(file_id)

    def write(self, root, file_id, payload):
        path = self.uri_for(root, file_id)
        if path.exists():
            return str(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return str(path)

    def write_stream(self, root, file_id, stream, max_bytes=MAX_BYTES):
        path = self.uri_for(root, file_id)
        if path.resolve() != path.absolute():
            raise ValueError("unsafe_storage_path")
        path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        created = False
        try:
            with path.open("xb") as target:
                created = True
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("payload_too_large")
                    target.write(chunk)
                    digest.update(chunk)
        except Exception:
            if created:
                path.unlink(missing_ok=True)
            raise
        return digest.hexdigest(), size

    def read(self, uri):
        return Path(uri).read_bytes()

    def root_from_uri(self, uri):
        path = PurePosixPath(str(uri).replace("\\", "/"))
        if path.parent.name == ".store" and path.parent.parent.name == "memos":
            return str(path.parent.parent.parent)
        raise ValueError("storage_uri")
