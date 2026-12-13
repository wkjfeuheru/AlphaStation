import asyncio
import json
import time

from fastapi.responses import StreamingResponse


from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.harness.runtime.event_replay import deliver
from finance_multiagent.infrastructure.events.streams import REPLAY_BATCH_SIZE
from finance_multiagent.infrastructure.events.streams import events_after
from finance_multiagent.infrastructure.cache.redis import redis_client


def event_stream(thread_id, cursor, request, turn_id=None, *, encode_seq=str):
    from finance_multiagent.application.api.security import session_stream
    return StreamingResponse(session_stream(request, _events(thread_id, cursor, request, turn_id, encode_seq)), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


async def _events(thread_id, cursor, request, turn_id=None, encode_seq=str):
    client = redis_client()
    pubsub = client.pubsub()
    heartbeat = time.monotonic()
    needs_replay = True
    pending = None
    try:
        await asyncio.to_thread(pubsub.subscribe, f"thread:{thread_id}")
        await asyncio.to_thread(pubsub.get_message, timeout=1.0)
        while not await request.is_disconnected():
            if needs_replay:
                page = await asyncio.to_thread(_replay, thread_id, cursor)
                frames, cursor = deliver(cursor, page, [], lambda _seq: None)
                for frame in frames:
                    if turn_id is None or frame.get("turn_id") == turn_id:
                        yield _format(frame,encode_seq)
                needs_replay = len(page) == REPLAY_BATCH_SIZE
                if needs_replay:
                    continue
            if pending is not None:
                frames, cursor = deliver(cursor, [], [pending], lambda _seq: None)
                for frame in frames:
                    if turn_id is None or frame.get("turn_id") == turn_id:
                        yield _format(frame,encode_seq)
                pending = None
            message = await asyncio.to_thread(pubsub.get_message, timeout=1.0)
            if message and message.get("type") == "message":
                pending = json.loads(message["data"])
                if pending.get("persistent") and pending["seq"] > cursor + 1:
                    needs_replay = True
            if time.monotonic() - heartbeat >= 15:
                needs_replay = True
                heartbeat = time.monotonic()
                yield ": heartbeat\n\n"
    finally:
        pubsub.close()
        client.close()


def _replay(thread_id, cursor):
    with session_factory()() as session:
        return events_after(session, thread_id, cursor)


def _format(frame, encode_seq=str):
    payload = {key: value for key, value in frame.items() if key not in {"event", "persistent"}}
    lines = []
    if frame.get("persistent") and frame.get("seq") is not None:
        lines.append("id: " + encode_seq(frame["seq"]))
    lines.append("event: " + frame["event"])
    lines.append("data: " + json.dumps(payload, ensure_ascii=False, default=str))
    return "\n".join(lines) + "\n\n"
