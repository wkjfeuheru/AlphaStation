"""Safety and measurement boundaries for the independent 12-case pilot."""

import pytest


def test_schedule_no_real_slots_and_pairs():
    from benchmarks.execution.pilot import schedule

    tasks = schedule()
    assert len(tasks) == 12 and all(
        t["synthetic"] and t["slot"] != "pending_real" for t in tasks
    )
    by_id = {t["id"]: t for t in tasks}
    assert by_id["A01"]["turns"] == by_id["J01"]["turns"]
    assert by_id["F01"]["turns"] == by_id["J10"]["turns"]
    assert by_id["B01"]["symbols"] == ["000858"]
    assert by_id["C01"]["symbols"] == ["000568"]


def test_query_scope_and_reuse_leave_semantic_tasks_and_recovery_intact():
    from benchmarks.execution.pilot import pilot_instructions, schedule

    prompts = {t["id"]: pilot_instructions(t) for t in schedule()}
    for key, prompt in prompts.items():
        if key in ("H01", "I01"):
            assert "不要在 JS 中再次取数" not in prompt
            continue
        assert "只查询" in prompt and "计算必需" in prompt
        assert "不要在 JS 中再次取数" in prompt and "仅补取" in prompt
    assert prompts["A01"] == prompts["J01"]
    assert "本题强制通过 execute_code" in prompts["J10"]


def test_deny_even_when_a_private_file_exists(tmp_path):
    from benchmarks.execution.pilot import Files
    from finance_multiagent.shared.errors import DomainError

    (tmp_path / "private").write_text("private")
    folder = tmp_path / "isolated"
    folder.mkdir()
    fs = Files(folder)
    for path in (
        "../private",
        str(tmp_path / "private"),
        "/etc/passwd",
        "..\\private",
        "C:\\private",
    ):
        with pytest.raises(DomainError):
            fs.execute("read", {"path": path})
    fs.execute("write", {"path": "report.csv", "content": "a,b"})
    assert (folder / "report.csv").read_text() == "a,b"
    assert fs.execute("read", {"path": "report.csv"})["content"] == "a,b"
    with pytest.raises(DomainError):
        fs.execute("write", {"path": "report.csv", "content": "oops"})


def test_unmatched_model_calls_do_not_disappear():
    from benchmarks.execution.pilot import reconcile

    calls = reconcile(
        {
            "decisions": [
                dict(id="s", name="tool_search", args={}),
                dict(id="1", name="made_up", args={}),
            ],
            "business": [],
            "sandbox": [],
        }
    )
    assert (
        len(calls) == 1 and calls[0]["attempts"] == 0 and calls[0]["tool"] == "made_up"
    )


def test_j10_raises_only_after_receipts_are_settled():
    from benchmarks.execution.faults import Controller
    from benchmarks.execution.pilot import after_program
    from benchmarks.execution.runner import Tools
    from finance_multiagent.shared.errors import DomainError

    t = Tools(40, Controller("J10"))
    after_program(t)
    t.receipts["x"] = ("a", {}, "1")
    t.program_id = "a"
    with pytest.raises(DomainError):
        after_program(t)
    after_program(t)
    assert len(t.client.controller.events) == 1


def test_pilot_only_uses_authorized_output(tmp_path):
    from benchmarks.execution.pilot import claim

    with pytest.raises(ValueError):
        claim(tmp_path, "J08")
    claim(tmp_path, "A01")
    with pytest.raises(FileExistsError):
        claim(tmp_path, "A01")
