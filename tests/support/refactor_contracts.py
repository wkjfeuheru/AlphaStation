"""Observable contracts frozen before the directory refactor; no external I/O."""
import hashlib
from dataclasses import asdict


def snapshot():
    from finance_multiagent.composition.web import app
    from finance_multiagent.agents.profiles import AgentProfile
    from finance_multiagent.agents.prompts import PROMPT_ROOT
    from finance_multiagent.agents.prompts import freeze_baseline
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.application.research.roles import catalog
    from finance_multiagent.shared.serialization import digest
    from finance_multiagent.harness.core.contracts import ToolCall
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.harness.core.contracts import ToolResult
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.tools.workspace import tool_specs
    from finance_multiagent.harness.ports import sandbox as programs
    from finance_multiagent.harness.tools.workspace import BashProgram

    packs = {}
    for name, (_, profiles, needs, _, _) in skills.CATALOG.items():
        files, version, _ = skills.pack_files(name)
        manifest = {
            "name": name, "version": version,
            "kind": {"report_comment": "delivery", "research_review": "review"}.get(name, "composite"),
            "allowed_profiles": profiles, "required_capabilities": needs,
            "files": {p: hashlib.sha256(raw).hexdigest() for p, raw in sorted(files.items())},
        }
        packs[name] = {"manifest": manifest, "fingerprint": digest(manifest)}
    schemas = {cls.__name__: cls.model_json_schema() for cls in (
        AgentProfile, ToolCall, ModelResponse, ToolResult, programs.Program,
        programs.PythonProgram, BashProgram, programs.BashResult, programs.CallFrame, programs.Result,
    )}
    # Merely creating definitions never calls the injected workspace backend.
    tools = {s.name: {"fingerprint": s.fingerprint, "schema": s.schema} for s in tool_specs(None)}
    context = asdict(RunContext("workspace", "user", "run", "root:fixture", "main"))
    context["allowed_tools"] = sorted(context["allowed_tools"])
    context["denied_tools"] = sorted(context["denied_tools"])
    return {
        "openapi": app.openapi(), "schemas": schemas, "tools": tools,
        "roles": {name: {"definition": role.model_dump(mode="json"), "fingerprint": role.fingerprint}
                  for name, role in catalog().items()},
        "packs": packs,
        "prompts": {p.relative_to(PROMPT_ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(PROMPT_ROOT.rglob("*")) if p.is_file()},
        "run_context": context,
        "baseline": freeze_baseline(workspace={"name": "研究", "tickers": ["discard"]}, agent_md="约束")[0],
        "digest": digest({"研究": [1, "USD"], "version": 2}),
    }
