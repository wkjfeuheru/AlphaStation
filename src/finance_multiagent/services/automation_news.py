"""Select dated news evidence and suppress repeat notifications."""

from datetime import timedelta
from hashlib import sha256
from urllib.parse import urlsplit

from ..core.domain import DomainError
from finance_multiagent.services.automation_market import timestamp


def news_result(kind, rule, raw, at, state):
    data = raw.get("data", raw) if isinstance(raw, dict) else raw
    if isinstance(data, dict):
        data = next(
            (
                data[k]
                for k in ("items", "item", "articles", "news", "results")
                if k in data
            ),
            None,
        )
    if not isinstance(data, list):
        raise DomainError("upstream_unavailable", "新闻源没有返回新闻列表")
    start = at - timedelta(days=1)
    seen = {k: v for k, v in state.get("seen", {}).items() if timestamp(v) >= start}
    selected = {}
    filters = [word.casefold() for word in rule.get("keywords", [])]
    for item in data:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("title"), str)
            or not item["title"].strip()
        ):
            raise DomainError("upstream_unavailable", "新闻记录缺少标题")
        published = timestamp(
            item.get("published_at") or item.get("publishedAt") or item.get("timestamp")
        )
        if not start < published <= at:
            continue
        title = item["title"].strip()
        blurb = str(item.get("summary") or item.get("description") or "")
        category = str(item.get("category") or "")
        if filters and not any(
            word in (title + " " + blurb + " " + category).casefold()
            for word in filters
        ):
            continue
        url = str(item.get("url") or "")
        if not url.startswith(("https://", "http://")) or not urlsplit(url).netloc:
            url = ""
        key = str(
            item.get("id")
            or item.get("event_id")
            or url
            or sha256((title + "\n" + published.isoformat()).encode()).hexdigest()
        )
        if kind == "important_news" and key in seen:
            continue
        selected[key] = {
            "id": key,
            "title": title[:350],
            "summary": blurb[:600],
            "url": url,
            "published_at": published.isoformat(),
        }
        seen[key] = published.isoformat()
    items = sorted(
        selected.values(),
        key=lambda item: timestamp(item["published_at"]),
        reverse=True,
    )
    title = "每日新闻" if kind == "daily_news" else "重要消息"
    result = {
        "title": title,
        "body": "\n".join(x["title"] for x in items[:20])
        or "过去 24 小时内没有匹配的新闻。",
        "items": items,
        "as_of": at.isoformat(),
    }
    return (
        result,
        ({"seen": seen} if kind == "important_news" else {}),
        bool(items or kind == "daily_news"),
    )
