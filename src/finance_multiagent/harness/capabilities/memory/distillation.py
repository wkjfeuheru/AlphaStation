import unicodedata
from .schemas import parse
from .prompts import EXTRACT


def content_key(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def validate_candidates(values, sources):
    found = {}
    for value in values:
        row = parse(value)
        if not set(row.source_event_ids) <= sources:
            raise ValueError("candidate source is outside the supplied log")
        identity = tuple(
            content_key(getattr(row, name, ""))
            for name in ("kind", "key", "text", "conditions", "situation", "action", "outcome")
        )
        if identity not in found:
            found[identity] = row
        else:
            prior = found[identity]
            prior.confidence = min(prior.confidence, row.confidence)
            prior.source_event_ids = list(dict.fromkeys(prior.source_event_ids + row.source_event_ids))[:32]
    return list(found.values())


PROMPT = (
    EXTRACT
    + """
从任务执行日志中异步总结。成功、失败、取消均提炼可复用的经验。
成功任务可有失败步骤，失败任务可有有效操作。明确拒绝保存的内容不得提炼。
排除一次性行情、无时效边界的判断和仅适用于本任务的要求。"""
)
