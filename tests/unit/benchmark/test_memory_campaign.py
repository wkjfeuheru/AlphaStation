from concurrent.futures import ThreadPoolExecutor
import pytest
from benchmarks.memory import dataset
from benchmarks.memory.budget import Ledger, BudgetStop
from benchmarks.memory.contracts import Spec, Target


def test_concurrent_pilot_and_global(tmp_path):
    ledger = Ledger(tmp_path, dataset.spec())

    def reserve(i):
        try:
            ledger.reserve("pilot", str(i), "deepseek-flash", "digest", 1000000, 125000)
            return True
        except BudgetStop:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(12))) == 3
    assert ledger.summary()["pilot"] == 9
    ledger.reserve("run", "other", "deepseek-flash", "digest", 95000000, 125000)
    with pytest.raises(BudgetStop):
        ledger.reserve("run", "again", "deepseek-flash", "other", 2, 1)
    assert ledger.summary()["held"] == 200


def test_replay_crash_and_billing(tmp_path):
    cfg = dataset.spec()
    ledger = Ledger(tmp_path, cfg)
    entry = ("pilot", "id", "deepseek-v4-pro", "hash", 1000, 1000)
    assert ledger.reserve(*entry) is None
    with pytest.raises(BudgetStop):
        Ledger(tmp_path, cfg).reserve(*entry)
    ledger.unknown("id")
    with pytest.raises(BudgetStop):
        ledger.reserve("run", "b", "text-embedding-v4", "h", 20, 0)
    ledger.settle("id", 500, 200, "file")
    assert ledger.summary()["spent"] == pytest.approx(0.0099)
    assert Ledger(tmp_path, cfg).reserve(*entry) == "file"
    with pytest.raises(BudgetStop):
        ledger.reserve(*entry[:3], "different", 1000, 1000)
    cfg.caps.total = 100
    with pytest.raises(BudgetStop):
        Ledger(tmp_path, cfg)


def test_overrun_blocks_next_request(tmp_path):
    ledger = Ledger(tmp_path, dataset.spec())
    ledger.reserve("run", "x", "text-embedding-v4", "h", 20, 0)
    with pytest.raises(BudgetStop):
        ledger.settle("x", 21, 0, "bad", billed=0.01)
    assert ledger.summary()["blocking"] == 1


def test_validation():
    for bad in ['{"a":0,"a":1}', '{"x":NaN}', "1e999"]:
        with pytest.raises(ValueError):
            dataset.parse(bad)
    cfg = dataset.spec().model_dump()
    cfg["caps"]["total"] = 201
    with pytest.raises(ValueError):
        Spec.model_validate(cfg)
    with pytest.raises(ValueError):
        Target.model_validate(
            dict(
                gold_id="x",
                kind="experience",
                decision="SHOULD_WRITE",
                operation="CREATE",
                requires_confirmation=False,
                source_event_ids=["e"],
                evidence_status="observed",
                facts=[
                    dict(
                        id="F",
                        field="action",
                        critical=True,
                        claim="checked",
                        sources=["wrong"],
                    )
                ],
                forbidden_claims=[],
            )
        )


def test_dataset_integrity(tmp_path):
    import json

    for name in dataset.TABLES:
        (tmp_path / f"{name}.jsonl").touch()
    case = dict(
        case_id="q",
        group_id="g",
        split="dev",
        task_type="recall",
        scenario="direct",
        provenance="manual",
        workspace_ref="w",
        actor_ref="a",
        as_of="2026-12-01T00:00:00Z",
        snapshot_id="v1",
        input_ref="raw",
    )
    (tmp_path / "raw").write_text("data")
    (tmp_path / "cases.jsonl").write_text(json.dumps(case))
    (tmp_path / "queries.jsonl").write_text(
        json.dumps(
            dict(
                case_id="q",
                query_id="q",
                query="?",
                corpus_version="v1",
                kind="experience",
            )
        )
    )
    (tmp_path / "corpus.jsonl").write_text(
        json.dumps(
            dict(
                memory_id="m",
                revision=1,
                namespace="w",
                kind="experience",
                category="success",
                source_ref="raw",
                visibility_ref="raw",
                value=dict(
                    text="t", conditions="", situation="s", action="a", outcome="o"
                ),
            )
        )
    )
    with pytest.raises(ValueError, match="incomplete"):
        dataset.validate(tmp_path, formal=False)
    (tmp_path / "qrels.jsonl").write_text(
        json.dumps(
            dict(
                query_id="q",
                memory_id="m",
                revision=1,
                relevance=3,
                validity="VALID",
                harmful_if_applied=False,
                reason="match",
            )
        )
    )
    assert dataset.validate(tmp_path, formal=False)["counts"]["qrels"] == 1
    with pytest.raises(ValueError, match="quota"):
        dataset.validate(tmp_path)
    with (tmp_path / "cases.jsonl").open("a") as f:
        f.write("\n" + json.dumps(dict(case, case_id="q2", split="test")))
    with pytest.raises(ValueError, match="crosses"):
        dataset.validate(tmp_path, formal=False)
