"""Source rights across admission, research views, calculation ancestry and versioned storage."""
from datetime import timedelta
from io import BytesIO
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from finance_multiagent.application.workspaces.knowledge_requests import Policy
from finance_multiagent.application.sources.service import SourceService
from finance_multiagent.infrastructure.persistence.models.knowledge import CalculationRecord
from finance_multiagent.infrastructure.persistence.models.knowledge import CleanupJob
from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Connector
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.application.provenance import evidence
from finance_multiagent.application.workspaces import knowledge_cleanup
from finance_multiagent.application.research import branches as branch_runtime
from finance_multiagent.application.research import root_state as root_execution
from finance_multiagent.application.research import orchestration as planning_runtime
from finance_multiagent.application.research import program_materials as sandbox_store
from finance_multiagent.application.research import delegation as subagents
from finance_multiagent.shared.clock import now

pytestmark = pytest.mark.skipif(os.getenv("FMA_S5_TEST") != "1", reason="isolated rights and storage tests")


@pytest.fixture
def source(factory, planned, monkeypatch):
    monkeypatch.setenv("FMA_S5_DATA_ENABLED", "1")
    registry = SourceService()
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
        values = dict(read=True, export=True, retention="response", retention_days=10, valid_until=now()+timedelta(days=10),
                      tool_contract={"capabilities":["data.disclosure"], "read_only":True, "caller_modes":["direct"]})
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
    from finance_multiagent.application.sources import service as registry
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
        from finance_multiagent.infrastructure.storage import objects as infrastructure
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
    from finance_multiagent.application.research.requests import task_view
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    from finance_multiagent.harness.ports.sandbox import PythonProgram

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
        from finance_multiagent.application.delivery.artifacts import write_artifact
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
    from support.native_fixtures import ScriptedModel as FakeListChatModel
    class ToolAwareFakeModel(FakeListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self
    from support.native_fixtures import MemoryCheckpoints as InMemorySaver
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER

    grant, call, _ = source
    with factory.begin() as s:
        grant(s)
    with factory() as s:
        ref = call(s)["provenance_id"]
        owner = root_execution.claim(s, planned)
        s.commit()
    kwargs = dict(mode="task", tools=[], checkpoint_thread=str(uuid4()),
        user_text=json.dumps({"provenance_id":ref, "text":"fixture-detail"}), on_token=lambda *_: None,
        should_stop=lambda: False, model=ToolAwareFakeModel(responses=["fixture-detail"]),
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


def test_custom_source_workspace_review_and_live_revocation(factory, planned, source, monkeypatch):
    from types import SimpleNamespace
    from finance_multiagent.application.research import agent_tools, execution, programs
    from finance_multiagent.application.sources.contracts import source_spec
    from finance_multiagent.shared.serialization import digest

    grant, call, calls = source
    with factory.begin() as s:
        row = grant(s, tool_contract=None)
        name = row.source + "::lookup"
        workspace = row.workspace_id
    task = SimpleNamespace(profile="data-research", workspace_id=workspace, brief={}, skill_binding=None,
                           tool_grant={"capabilities": ["data.disclosure", "data.market"]})
    plan = SimpleNamespace(id=planned, workspace_id=workspace, orchestration={"constraints": {}},
                           root_spec={"brief": {}, "outputs_spec": {}, "tool_grant": task.tool_grant})

    def visible(s):
        return {v.qualified_name: (v, spec) for v, spec in execution.surface(s, task)}

    with factory() as s:
        assert name not in visible(s) and name not in agent_tools.remote_tools(s, plan)
        with pytest.raises(DomainError, match="自定义连接器"):
            call(s)
        assert not calls
    contract = dict(capabilities=["data.market", "data.disclosure"], read_only=True, caller_modes=["direct"])
    with factory.begin() as s:
        grant(s, 1, tool_contract=contract)
    with factory() as s:
        view, schema = visible(s)[name]
        assert agent_tools.remote_tools(s, plan)[name][0] == view
        spec = source_spec(name, "query", schema["input_schema"], lambda args: args, view=view)
        assert spec.read_only and spec.caller_modes == {"direct"}
        task.tool_grant["capabilities"].remove("data.market")
        assert name not in visible(s) and name not in agent_tools.remote_tools(s, plan)
        task.tool_grant["capabilities"].append("data.market")
        task.tool_grant["deny"] = ["*::lookup"]
        assert name not in visible(s) and name not in agent_tools.remote_tools(s, plan)
        task.tool_grant["deny"] = []
        task.workspace_id = uuid4()
        assert name not in visible(s)
        task.workspace_id = workspace
        # Even alongside a built-in tool, a captured custom name cannot extend a child role.
        captured = {name: digest(schema), "iwencai::query_market_data": "other"}
        child = SimpleNamespace(effective_grant={"tools": captured})
        assert name not in agent_tools.live_tools(s, plan, child)
        monkeypatch.setenv("FMA_S4_READ_TOOLS", name)
        with pytest.raises(DomainError) as denied:
            programs.grants(s, plan, SimpleNamespace(tools=[name]), {"javascript": "image"})
        assert denied.value.code == "permission_denied"
        connector = s.scalar(select(Connector).where(Connector.name == row.source))
        connector.enabled_tools = []
        s.flush()
        assert name not in visible(s)
        connector.enabled_tools = ["lookup"]
        connector.endpoint += "/changed"
        s.flush()
        assert name not in visible(s)
        with pytest.raises(DomainError):
            call(s)
        assert not calls
    with factory.begin() as s:
        grant(s, 2, tool_contract={**contract, "read_only": False})
    with factory() as s:
        assert name not in agent_tools.remote_tools(s, plan)
        with pytest.raises(DomainError) as denied:
            call(s)
        assert denied.value.code == "capability_unavailable" and not calls
