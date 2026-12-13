from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event


def test_task_does_not_return_while_heartbeat_is_still_using_resources(monkeypatch):
    from finance_multiagent.application.research import task_worker
    from finance_multiagent.harness.runtime.launcher import TurnCancelled

    entered, finish_write, returned = Event(), Event(), Event()

    def heartbeat(ids, done, lost):
        entered.set()
        assert finish_write.wait(3)

    def cancelled(session, ids):
        assert entered.wait(3)
        raise TurnCancelled()

    monkeypatch.setattr(task_worker, "renew", heartbeat)
    monkeypatch.setattr(task_worker, "session_factory", lambda: lambda: nullcontext(object()))
    monkeypatch.setattr(task_worker, "context", cancelled)

    def dispatch():
        task_worker.dispatch_task(("plan", "task", "run"))
        returned.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(dispatch)
        try:
            assert entered.wait(3)
            assert not returned.wait(.1), "task returned while heartbeat still owned resources"
        finally:
            finish_write.set()
        future.result(timeout=3)
    assert returned.is_set()
