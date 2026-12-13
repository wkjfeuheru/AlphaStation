"""Normalize one run's append-only event stream without counting wrappers twice."""


def normalize(events):
    seen = {}
    calls = {}
    finished = set()
    attempts = set()
    for event in sorted(events, key=lambda e: e["seq"]):
        key = event["seq"]
        if key in seen:
            if seen[key] != event:
                raise ValueError("conflicting event")
            continue
        seen[key] = event
        kind = event["type"]
        if kind not in ("intent", "attempt", "result"):
            continue
        ident = event["id"]
        if ident in finished:
            raise ValueError("event after terminal status")
        if kind == "intent":
            if ident in calls:
                raise ValueError("duplicate intent")
            calls[ident] = dict(
                id=ident,
                tool=event["tool"],
                args=event["args"],
                attempts=0,
                control=event.get("control", False),
            )
        elif ident not in calls:
            raise ValueError("orphan attempt/result")
        elif kind == "attempt":
            marker = (ident, event["attempt_id"])
            if marker not in attempts:
                calls[ident]["attempts"] += 1
                attempts.add(marker)
        else:
            finished.add(ident)
            calls[ident].update(
                {
                    k: event[k]
                    for k in (
                        "status",
                        "rows",
                        "denied",
                        "reused",
                        "warranted",
                        "error",
                    )
                    if k in event
                }
            )
    if set(calls) != finished:
        raise ValueError("missing terminal status")
    return list(calls.values())
