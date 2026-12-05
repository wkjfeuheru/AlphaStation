"""Source rights across admission, research views, calculation ancestry and versioned storage."""
from datetime import timedelta
from io import BytesIO
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from finance_multiagent.api.knowledge import Policy
from finance_multiagent.data.registry import McpRegistry
from finance_multiagent.db.knowledge import CalculationRecord, CleanupJob, EvidenceItem, ProvenanceAccess
from finance_multiagent.db.models import Artifact, Connector, Plan, ProvenanceRecord, Task, TaskRun
from finance_multiagent.core.domain import DomainError
from finance_multiagent.core.ids import decode_id, encode_id
from finance_multiagent.core.infra import bucket_name, object_store
from finance_multiagent.provenance import evidence
from finance_multiagent.knowledge import knowledge_cleanup
from finance_multiagent.runtime.roots import branch_runtime, root_execution
from finance_multiagent.runtime.planning import planning_runtime
from finance_multiagent.execution.sandbox import sandbox_store
from finance_multiagent.runtime.subagents import subagents
from finance_multiagent.core.clock import now

pytestmark = pytest.mark.skipif(os.getenv("FMA_S5_TEST") != "1", reason="isolated rights and storage tests")


@pytest.fixture
def source(factory, planned, monkeypatch):
    monkeypatch.setenv("FMA_S5_DATA_ENABLED", "1")
    registry = McpRegistry()
    name = "rights-" + uuid4().hex[:12]
    calls = []
    def fetch(*args):
        calls.append(True)
        return {"value": "fixture-detail"}
    monkeypatch.setattr(registry, "_upstream", fetch)
    with factory.begin() as s:
        workspace = s.get(Plan, planned).workspace_id
        connector = Connector(id=uuid4(), name=name, kind="mcp", display_name=name, transport="streamable_http",
            endpoint="http://fixture.invalid/mcp", created_by="test", created_at=now(), updated_at=now(), enabled_tools=["lookup"],
            discovered_tools=[{"name":"lookup", "input_schema":{"type":"object"}}])
        s.add(connector)
        s.flush()
        ident = connector.id
    def grant(s, version=0, **kwargs):
        connector = s.get(Connector, ident)
        values = dict(read=True, export=True, retention="response", retention_days=10, valid_until=now()+timedelta(days=10))
        values.update(kwargs)
        return evidence.register(s, workspace, connector, "lookup", Policy(source=name, tool="lookup",
            basis="isolated fixture only", expected_version=version, schema_hash=evidence.schema_hash(connector,"lookup"),
            **values))
    def call(s):
        return registry.call(s, connector_name=name, original_name="lookup", params={}, workspace_id=workspace,
            turn_id=None, plan_id=planned, task_run_id=None, agent="leader")
    yield grant, call, calls
    with factory.begin() as s:
        s.delete(s.get(Connector, ident))


@pytest.mark.parametrize("authorized", [False, True])
def test_external_admission_switch_precedes_network(factory, source, monkeypatch, authorized):
    grant, call, calls = source
    with factory.begin() as s:
        if authorized:
            grant(s)
    monkeypatch.delenv("FMA_S5_DATA_ENABLED")
    with factory() as s, pytest.raises(DomainError):
        call(s)
    assert calls == []


@pytest.mark.parametrize("change", ["retention_days", "valid_until"])
def test_shorter_policy_schedules_older_receipts(factory, source, change, monkeypatch):
    grant, call, _ = source
    stamp = now()
    with factory.begin() as s:
        grant(s)
    with factory() as s:
        ref = decode_id("prv", call(s)["provenance_id"])
        s.get(ProvenanceRecord, ref).created_at = stamp-timedelta(days=2)
        s.commit()
    with factory.begin() as s:
        grant(s, 1, **({"retention_days":1} if change=="retention_days" else {"valid_until":stamp+timedelta(minutes=1)}))
    future = stamp+timedelta(minutes=2)
    monkeypatch.setattr(evidence, "now", lambda: future)
    monkeypatch.setattr(knowledge_cleanup, "now", lambda: future)
    with factory() as s:
        knowledge_cleanup.schedule_expired(s)
        job = s.scalar(select(CleanupJob).where(CleanupJob.target_id==ref))
        assert job and s.get(ProvenanceAccess, ref).state == "expired"
        knowledge_cleanup._expire(s, job)
        assert s.get(ProvenanceAccess, ref).state == "purged"


def test_expiry_erases_only_exact_key_including_versions_and_delete_markers(factory, source, monkeypatch):
    from minio.commonconfig import ENABLED
    from minio.versioningconfig import VersioningConfig
    from finance_multiagent.data import registry
    grant, call, _ = source
    store, bucket = object_store(), bucket_name()
    if not store.bucket_exists(bucket):
        store.make_bucket(bucket)
    store.set_bucket_versioning(bucket, VersioningConfig(ENABLED))
    monkeypatch.setattr(registry, "INLINE_RESULT_BYTES", 1)
    backup_limit = now()+timedelta(days=5)
    with factory.begin() as s:
        grant(s, backup_retention_until=backup_limit)
    with factory() as s:
        prv = decode_id("prv", call(s)["provenance_id"])
        parent = s.get(ProvenanceRecord, prv)
        artifact = s.get(Artifact, decode_id("art", parent.result_artifact_ref["artifact_id"]))
        key = artifact.storage_uri.split("/",3)[3]
        sibling = key + ".other"
        for name in [key, sibling]:
            store.put_object(bucket, name, BytesIO(b"other"), 5)
        store.remove_object(bucket, key)
        access = s.get(ProvenanceAccess, prv)
        access.expires_at = now()-timedelta(seconds=1)
        s.commit()
        knowledge_cleanup.schedule_expired(s)
        job = s.scalar(select(CleanupJob).where(CleanupJob.target_id==prv))
        from finance_multiagent.core import infrastructure
        with monkeypatch.context() as patch:
            patch.setattr(infrastructure, "object_store", lambda: store)
            patch.setattr(store, "remove_object", lambda *args, **kwargs: None)
            with pytest.raises(DomainError, match="版本"):
                knowledge_cleanup._expire(s, job)
        assert access.state == "expired" and parent.result_artifact_ref
        knowledge_cleanup._expire(s, job)
        assert s.get(ProvenanceAccess, prv).state == "purged"
        names = [o.object_name for o in store.list_objects(bucket,prefix=key,recursive=True,include_version=True)]
        assert names == [sibling]
        assert job.progress["backup"] == {"status":"unverified","retention_until":backup_limit.isoformat()}


def test_derived_rights_and_historical_views(factory, planned, source):
    from finance_multiagent.api.planning import task_view
    from finance_multiagent.db.execution import PlanRun
    from finance_multiagent.execution.sandbox.sandbox_contract import PythonProgram

    grant, call, _ = source
    store = object_store()
    if not store.bucket_exists(bucket_name()):
        store.make_bucket(bucket_name())
    with factory.begin() as s:
        grant(s)
    with factory() as s:
        ref = call(s)["provenance_id"]
        plan = s.get(Plan, planned)
        ev = EvidenceItem(id=uuid4(),workspace_id=plan.workspace_id,plan_id=planned,
            provenance_id=decode_id("prv",ref),ordinal=0,metadata_json={"locator":{"row":1}},created_at=now())
        s.add(ev)
        owner = root_execution.claim(s,planned)
        subagents.dispatch(s,owner,{"role_id":"industry_analyst","base_version":plan.plan_version,
            "goal":"核验样本","input_refs":[encode_id("ev",ev.id)]},request_id="scope-test")
        child, = branch_runtime.claim(s,planned,capacity=1)
        task, run = s.get(Task,child["task_id"]), s.get(TaskRun,child["run_id"])
        material = encode_id("ev",ev.id)
        from finance_multiagent.runtime.planning.plan_executor import write_artifact
        memo = write_artifact(s,plan,task,run,"subagent/qualitative","fixture-detail",kind="analysis")
        s.flush()
        artifacts = [s.get(Artifact,decode_id("art",memo["artifact_id"]))]
        for depth in range(2):
            program = PythonProgram(code="pass", input_refs=[material], required_outputs=["out.txt"])
            execution = sandbox_store.enqueue(s,task,"python","stage"+str(depth),"sha256:test",program,{}, "fixture",run=run)
            output = sandbox_store.write_outputs(s,plan,task,run,execution,{},{"out.txt":b"fixture-detail"})
            assert output["provenance_ids"] == [ref]
            # Pre-flattening metadata should still be usable and honor later revocation.
            s.flush()
            legacy = s.get(CalculationRecord,execution.id)
            legacy.metadata_json = {**legacy.metadata_json,"provenance_ids":[]}
            sandbox_store.change(s, execution, "succeeded")
            material = output["artifact_refs"][0]["artifact_id"]
            s.flush()
            artifacts.append(s.get(Artifact,decode_id("art",material)))
        run.resolved_inputs = {"arguments":{"raw":"fixture-detail"}, "material_refs":[encode_id("ev",ev.id)]}
        run.output_ports = {"result":{"summary":"fixture-detail","artifact_refs":[{"artifact_id":material}]}}
        root_run = s.get(PlanRun,owner["run_id"])
        root_run.output_ports = {"summary":"fixture-detail"}  # Earlier planner summaries may omit citation IDs.
        s.commit()
        for art in artifacts:
            evidence.require_artifact_access(s,art,"export")
        assert "fixture-detail" in json.dumps(task_view(s,task,True),default=str)
        grant(s,1,export=False)
        s.commit()
        for art in artifacts:
            evidence.require_artifact_access(s,art)
            with pytest.raises(DomainError):
                evidence.require_artifact_access(s,art,"export")
        grant(s,2,read=False,export=False)
        s.commit()
        for art in artifacts:
            with pytest.raises(DomainError):
                evidence.require_artifact_access(s,art)
        for value in (task_view(s,task,True)["task_runs"], subagents.instances(s,planned),
                      planning_runtime.observations(s,plan)["earlier_outputs"]):
            assert "fixture-detail" not in json.dumps(value,default=str)
            assert "availability" in json.dumps(value,default=str)


def test_restored_model_checkpoint_rechecks_rights_before_reusing_answer(factory, planned, source):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langgraph.checkpoint.memory import InMemorySaver
    from finance_multiagent.agent.runtime import run_agent
    from finance_multiagent.runtime.tasks.execution_context import ROOT_OWNER

    grant, call, _ = source
    with factory.begin() as s:
        grant(s)
    with factory() as s:
        ref = call(s)["provenance_id"]
        owner = root_execution.claim(s, planned)
        s.commit()
    kwargs = dict(mode="task", tools=[], checkpoint_thread=str(uuid4()),
        user_text=json.dumps({"provenance_id":ref, "text":"fixture-detail"}), on_token=lambda *_: None,
        should_stop=lambda: False, model=FakeListChatModel(responses=["fixture-detail"]),
        saver=InMemorySaver(), resume_checkpoint=True)
    marker = ROOT_OWNER.set(owner)
    try:
        assert run_agent(**kwargs)[0] == "fixture-detail"
        with factory.begin() as s:
            grant(s, 1, read=False)
        with pytest.raises(DomainError, match="授权|受限"):
            run_agent(**kwargs)
    finally:
        ROOT_OWNER.reset(marker)
