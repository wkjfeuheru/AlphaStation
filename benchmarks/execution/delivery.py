"""Schemas for model submissions. The public answer contains only the business rows."""

import json

from finance_multiagent.harness.core.completion import parse_result

VERSION = "rows.1"


def fields_for(task):
    op = task["nodes"][-1]["op"]
    if op in ("ratio", "growth", "condition"):
        return ["value"]
    return task["nodes"][0]["fields"]


def schema_for(task, turn=None):
    if task["action"] != "execute" or (turn is not None and turn != len(task["turns"])):
        return None
    columns = {
        "symbol": {"type": "string", "pattern": "^[0-9]{6}$", "maxLength": 6},
        "year": {"type": "integer"},
    }
    for field in fields_for(task):
        columns[field] = {"type": "string" if field == "title" else "number"}
    row = dict(
        type="object",
        properties=columns,
        required=list(columns),
        additionalProperties=False,
    )
    return dict(
        type="object",
        required=["rows"],
        additionalProperties=False,
        properties={
            "rows": dict(type="array", items=row),
            "notes": dict(
                type="string",
                description="可选的口径或限制说明，单独记录，不写入交付正文。",
            ),
        },
    )


def unpack(content, schema):
    """Never extract a JSON substring, convert values, or move stray fields."""
    packet = parse_result(content, schema)
    answer = json.dumps({"rows": packet["rows"]}, ensure_ascii=False, allow_nan=False)
    return answer, packet.get("notes")


def contracts(tasks):
    return {t["id"]: schema_for(t) for t in tasks if t["action"] == "execute"}
