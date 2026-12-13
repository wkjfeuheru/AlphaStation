import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from finance_multiagent.harness.core.messages import HumanMessage
from finance_multiagent.harness.core.messages import SystemMessage

from finance_multiagent.application.conversations.context import compact
from finance_multiagent.application.api import files
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.workspaces import files as file_service
from finance_multiagent.application.workspaces.service import _money


def test_b13_rejects_non_finite_budget_values():
    assert str(_money("1.25")) == "1.25"
    for raw in ("NaN", "Infinity", "-Infinity"):
        with pytest.raises(DomainError) as error:
            _money(raw)
        assert error.value.code == "validation_failed"


def test_b17_upload_forwards_stream_without_reading(monkeypatch):
    upload = SimpleNamespace(size=None, filename="report.txt", content_type="text/plain",
                             file=object(), read=AsyncMock(return_value=b"unused"))
    captured = {}

    async def run(function, *args):
        captured["function"], captured["args"] = function, args

    monkeypatch.setattr(files, "run_in_threadpool", run)
    asyncio.run(files.upload_file(SimpleNamespace(state=SimpleNamespace(request_id="req")),
                                  "workspace", None, upload, None))
    upload.read.assert_not_awaited()
    assert captured["function"] is file_service.upload_file
    assert captured["args"][:3] == (None, "workspace", None)
    assert captured["args"][5] is upload.file


def test_b17_upload_rejects_declared_oversize_without_stream(monkeypatch):
    upload = SimpleNamespace(size=6, filename="report.txt", content_type="text/plain",
                             file=object(), read=AsyncMock())
    monkeypatch.setattr(files, "MAX_BYTES", 5, raising=False)
    with pytest.raises(DomainError, match="200 MB"):
        asyncio.run(files.upload_file(None, "workspace", None, upload, None))
    upload.read.assert_not_awaited()


def test_b13_download_uses_utf8_filename(monkeypatch):
    item = SimpleNamespace(name="年报.txt", sha256="demo", mime="text/plain")
    monkeypatch.setattr(file_service, "file_bytes", lambda *_: (item, b"data"))
    response = files.download_file("file", None)
    assert response.body == b"data"
    assert "filename*=UTF-8''%E5%B9%B4%E6%8A%A5.txt" in response.headers["content-disposition"]


def test_b14_duplicate_is_detected_before_write(monkeypatch):
    session = Mock()
    session.scalar.return_value = True
    monkeypatch.setattr(file_service, "current_user", lambda _: None)
    workspace = SimpleNamespace(id="test", status="active", root_path="some-root")
    monkeypatch.setattr(file_service, "owned_workspace", lambda *args, **kwargs: workspace)
    store = Mock()
    monkeypatch.setattr(file_service, "STORE", store)
    with pytest.raises(DomainError) as error:
        file_service._upload_file(session, "test", None, "report.txt", "text/plain", BytesIO(b"abc"), "req")
    assert error.value.code == "conflict"
    store.write_stream.assert_not_called()


def test_b17_existing_summary_survives_large_current_turn(tmp_path):
    summary = SystemMessage(content="上个回合的长期摘要", name="context_summary")
    message = HumanMessage(content="x" * 21_000)
    result = compact([summary, message], "thread", Mock(), tmp_path, window=10_000, reserve=512)
    assert result == [summary, message]


def test_b06_model_error_with_usage_still_settles():
    from uuid import uuid4

    from finance_multiagent.harness.core.messages import AIMessage
    from types import SimpleNamespace as ChatGeneration, SimpleNamespace as LLMResult
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.harness.capabilities.budget.service import UsageCallback

    budget = Mock(spec=ModelBudget)
    handler = UsageCallback(budget, "standard", 200)
    call = uuid4()
    handler.on_chat_model_start({}, [[HumanMessage(content="test")]], run_id=call, invocation_params={})
    budget.reserve.assert_called_once()
    result = LLMResult(generations=[[ChatGeneration(message=AIMessage(content="", usage_metadata={
        "input_tokens": 100, "output_tokens": 10, "total_tokens": 110,
    }))]])
    handler.on_llm_error(RuntimeError(), run_id=call, response=result)
    budget.settle.assert_called_once()
    assert budget.settle.call_args.args[:3] == (call, 100, 10)


def test_b06_unknown_usage_keeps_reservation():
    from uuid import uuid4

    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.harness.capabilities.budget.service import UsageCallback

    budget = Mock(spec=ModelBudget)
    handler = UsageCallback(budget, "standard", 200)
    call = uuid4()
    handler.on_chat_model_start({}, [[HumanMessage(content="test")]], run_id=call, invocation_params={})
    handler.on_llm_error(TimeoutError(), run_id=call)
    budget.reserve.assert_called_once()
    budget.settle.assert_not_called()
    budget.mark_unknown.assert_called_once_with(call)


def test_report_risk_section_uses_frozen_dates_without_optional_indicator_suggestions(monkeypatch):
    import json
    from uuid import uuid4
    from finance_multiagent.application.delivery.reports import writer as report_writer

    def model(**kwargs):
        assert kwargs.get("prompt") == "frozen Leader context + focus"
        assert "frozen skill" in kwargs["user_text"]
        result = {}
        for key, spec in kwargs["output_schema"]["properties"].items():
            fields = spec["properties"]
            result[key] = {
                "body": fields["body"]["enum"][-1],
                "indicators": ["operating_income_1"] if key == "财务分析" else [],
            }
        if ":edit:" not in kwargs["checkpoint_thread"]:
            result["财务分析"]["indicators"] = []
        if "风险提示" in result:
            result["风险提示"]["indicators"] = ["date_is_not_a_numeric_indicator"]
        return json.dumps(result, ensure_ascii=False), {}, None

    monkeypatch.setattr(report_writer, "run_agent", model)
    refs = [{"fact_id": key+"_1", "metric": key, "request_id": "req_"+key, "value": "12", "unit": "元",
             "as_of": date}
            for key, date in [("last_price", "2026-11-29"), ("operating_income", "2026-10-31")]]
    answer, _, _ = report_writer.author(
        SimpleNamespace(inputs={"ticker": "DEMO", "as_of": "2026-11-29"}, title="demo"),
        SimpleNamespace(brief={}), SimpleNamespace(id=uuid4()), {"source_facts": refs}, lambda: False, "frozen skill",
        system="frozen Leader context + focus")
    report = json.loads(answer)["report"]
    assert "{{cite:last_price_1,operating_income_1}}" in report
    assert "date_is_not_a_numeric_indicator" not in report
