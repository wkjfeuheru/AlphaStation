"""Content-addressed skill manifests and immutable published views."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import hashlib
import yaml
from finance_multiagent.shared.errors import DomainError, require
from finance_multiagent.shared.serialization import digest

@dataclass(frozen=True)
class BundleView:
    name: str
    version: str
    fingerprint: str
    manifest_hash: str
    bundle_uri: str
    manifest: dict

@dataclass(frozen=True)
class SkillView:
    status: str
    user_selectable: bool
    kind: str
    adapter: str

def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _header(files):
    raw = files.get("SKILL.md")
    require(raw is not None, "skill_bundle_unavailable", "技能包缺少 SKILL.md")
    text = raw.decode("utf-8-sig")
    require(text.startswith("---"), "skill_bundle_unavailable", "SKILL.md 缺少 frontmatter")
    return yaml.safe_load(text.split("---", 2)[1]) or {}


def _title(raw, fallback):
    for line in raw.decode("utf-8-sig").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def read_file(bundle, path, read_blob):
    require(
        path in bundle.manifest["files"]
        and ".." not in PurePosixPath(path).parts
        and not PurePosixPath(path).is_absolute(),
        "invalid_argument",
        "非法技能文件路径",
    )
    require(
        digest(bundle.manifest) == bundle.fingerprint == bundle.manifest_hash,
        "skill_bundle_unavailable",
        "技能清单校验失败",
    )
    try:
        raw = read_blob(bundle.bundle_uri, path)
    except Exception as error:
        raise DomainError("skill_bundle_unavailable", "历史技能文件不可读") from error
    require(sha(raw) == bundle.manifest["files"][path], "skill_bundle_unavailable", "技能文件校验失败")
    return raw

