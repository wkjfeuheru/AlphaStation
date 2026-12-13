"""Execution tickets, scoped input snapshots and verified output publication."""
import base64
import hashlib
import json
import mimetypes


from finance_multiagent.application.runtime import sandbox as broker
from finance_multiagent.application.research import delegation as subagents
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.ports.sandbox import INPUT_BYTES
from finance_multiagent.harness.ports.sandbox import OUTPUT_BYTES
from finance_multiagent.shared.errors import require


from finance_multiagent.infrastructure.persistence.program_queue import check_capacity, setting, public, event, change, prior, enqueue, lock_capacity, queued_count, queued, reserve


def bindings(session, plan, refs):
    frozen = []
    for ref in dict.fromkeys(refs):
        kind, row = subagents.material(session, plan, ref)
        if kind=="ev":
            fingerprint = row.metadata_json.get("content_hash")
        else:
            fingerprint = row.result_hash if kind=="prv" else row.sha256
        require(fingerprint, "input_fingerprint_mismatch", "材料缺少可校验指纹")
        size = None if kind in {"prv","ev"} else row.size_bytes
        require(size is None or size <= INPUT_BYTES, "payload_too_large", "冻结材料超过沙箱输入限制")
        frozen.append((ref, fingerprint))
    return frozen



def materialize(session, plan, frozen):
    from finance_multiagent.application.sources.service import read_provenance_result
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    from finance_multiagent.application.workspaces.tool_files import verified_stream

    files, index, remaining = {}, {}, INPUT_BYTES
    for num, (ref, fingerprint) in enumerate(frozen, 1):
        kind, row = subagents.material(session, plan, ref)
        name = f"material-{num}"
        if kind == "prv":
            require(row.result_hash == fingerprint, "input_fingerprint_mismatch", "证据内容已变化")
            raw = json.dumps(read_provenance_result(session, row), ensure_ascii=False, allow_nan=False).encode()
        elif kind=="ev":
            from finance_multiagent.application.provenance.evidence import read_item
            require(row.metadata_json.get("content_hash")==fingerprint,"input_fingerprint_mismatch","证据内容已变化")
            raw = json.dumps(read_item(session,row),ensure_ascii=False,allow_nan=False).encode()
        elif kind == "art":
            require(row.sha256 == fingerprint, "input_fingerprint_mismatch", "产物内容已变化")
            raw = read_artifact(row)
        else:
            with verified_stream(session, plan.workspace_id, ref, fingerprint) as (_, stream):
                raw = stream.read(remaining + 1)
        require(len(raw) <= remaining, "payload_too_large", "冻结材料超过沙箱输入限制")
        files[name], index[ref] = base64.b64encode(raw).decode(), name
        remaining -= len(raw)
    return index, files



def verified_outputs(row, snapshot):
    required = row.configuration["required_outputs"]
    content = {}
    missing = []
    remaining = OUTPUT_BYTES
    for name in required:
        info = snapshot["files"].get(name)
        if info is None:
            missing.append(name)
            continue
        require(0 <= info["bytes"] <= remaining, "payload_too_large", "沙箱输出超过存储限额")
        data = broker().request("GET", f"executions/{row.id}/files/{name}", binary=True)
        require(len(data) == info["bytes"] and hashlib.sha256(data).hexdigest() == info["sha256"],
                "input_fingerprint_mismatch", "沙箱产物未通过内容校验")
        remaining -= len(data)
        content[name] = data
    return content, missing



def write_outputs(session, plan, task, run, row, result, content):
    from finance_multiagent.application.delivery.artifacts import write_artifact

    from finance_multiagent.application.provenance import evidence
    refs = [*row.configuration["input_refs"], *result.get("provenance_ids", []), *evidence.material_refs(run.resolved_inputs)]
    receipts = evidence.source_receipts(session, refs, plan.workspace_id)
    evidence.require_receipts(session, receipts)
    artifacts = [write_artifact(session, plan, task, run, f"sandbox/{row.id}/{name}", data,
                kind="file",
                mime=mimetypes.guess_type(name)[0] or "application/octet-stream")
                 for name, data in content.items()]
    from finance_multiagent.infrastructure.persistence.models.knowledge import CalculationRecord
    record = session.get(CalculationRecord,row.id)
    metadata = {"parameters":row.configuration.get("parameters"), "assumptions":row.configuration.get("assumptions"),
                "language":row.language,"input_refs":list(dict.fromkeys(refs)),
                "input_fingerprint":row.stage_hash,"code_ref":row.source_ref,
                "environment":row.configuration["image"],"output_refs":artifacts,
                "provenance_ids":receipts}
    if record is None:
        session.add(CalculationRecord(execution_id=row.id,workspace_id=plan.workspace_id,
            plan_id=plan.id, task_run_id=None if row.plan_run_id else run.id,
            plan_run_id=run.id if row.plan_run_id else None, metadata_json=metadata,created_at=now()))
    return {**result, "provenance_ids":receipts, "artifact_refs": artifacts, "source_ref":row.source_ref,
            "execution_id":str(row.id)}

