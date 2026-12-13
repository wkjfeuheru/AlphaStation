import json

import pytest


def test_start_guard_rejects_untrusted_database_and_prevents_model_requests(
    tmp_path, monkeypatch
):
    from benchmarks.execution.campaign import execute

    monkeypatch.setenv("POSTGRES_DB", "prod")
    with pytest.raises(ValueError):
        execute(tmp_path, "not-a-key")
    assert not list(tmp_path.iterdir())


def test_data_manifest_and_recording_with_failed_task(tmp_path):
    from benchmarks.execution.campaign import run_once
    from benchmarks.execution.pilot import schedule

    def fail(factory, task, model, files, record):
        record.update(
            requests=2,
            tokens=None,
            usage=[{"input_tokens": 50, "output_tokens": 5}],
            business=[],
        )
        raise TimeoutError()

    task = schedule()[0]
    outcome = run_once(tmp_path, task, None, None, run=fail)
    assert outcome["failure"] == "TimeoutError"
    assert json.loads((tmp_path / "A01.json").read_text())["tokens"] is None
    with pytest.raises(FileExistsError):
        run_once(tmp_path, task, None, None, run=fail)
