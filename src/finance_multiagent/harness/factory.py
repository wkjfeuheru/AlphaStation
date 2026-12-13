"""Assemble the shared engine from role configuration and injected services."""
from dataclasses import replace
from .core.engine import AgentEngine
from .tools.registry import ToolRegistry, ToolSpec
from .tools.dispatcher import ToolDispatcher
from .tools.catalog import DynamicTools
from .runtime.invocations import InvocationIdentity


def build_engine(*, model, tools, gateway, checkpoints, prompt, middleware=(), output_schema=None,
                 role="main", input_source=None, profile=None, ptc_runtime=None, skill_validator=None, tool_filter=None,
                 program_completion=False, preload_tools=(), search_hints=None):
    schema = output_schema.model_json_schema() if hasattr(output_schema, "model_json_schema") else output_schema
    if program_completion and (role != 'main' or schema is None or profile is None or not profile.ptc):
        raise ValueError('program completion requires a main PTC agent with an output schema')
    original_source = getattr(tools, "refresh", None) or (lambda: tools)
    def provider():
        def enabled(tool):
            if profile is None:
                return True
            return not ((not profile.skills and tool.name in {"skill_search", "skill_load", "load_skill"}) or
                        (profile.memory == "off" and tool.name.startswith("memory")) or
                        (profile.planning != "global" and tool.name == "write_todos") or
                        (not profile.delegate and tool.name in {"task", "task_wait", "agent_dispatch", "agent_wait"}) or
                        (not profile.ptc and tool.name == "execute_code"))
        return [tool for tool in original_source() if enabled(tool)]
    capabilities, owned = configured_capabilities(provider, role, profile=profile, ptc_runtime=ptc_runtime,
        skill_validator=skill_validator, completion_schema=schema if program_completion else None)
    catalog = DynamicTools(provider, preload_tools=preload_tools, search_hints=search_hints,
                           on_load=getattr(tools, "on_load", None), eligible=tool_filter)

    def source():
        specs = [*catalog.tools, *(tool for capability in capabilities for tool in capability.tools)]
        for tool in catalog.visible():
            if tool.name in owned:
                continue
            def invoke(args, context, selected=tool):
                return selected.call_with_fields(**args)
            if tool.trusted_spec is not None:
                specs.append(replace(tool.trusted_spec, handler=invoke))
                continue
            specs.append(ToolSpec(getattr(tool, "qualified_name", tool.name), tool.description, tool.schema, invoke,
                                  read_only=tool.name == "read", resource_policy="application",
                                  executor_kind="ptc" if tool.name == "execute_code" else "direct",
                                  receipt_policy=getattr(tool, "receipt_policy", "gateway")))
        return specs

    registry = ToolRegistry(source)
    hooks = [*middleware, catalog, *capabilities]
    if role == "subagent" and schema is not None:
        from .capabilities.subagent.middleware import SubagentOutputMiddleware
        from .capabilities.subagent.results import ResultLimits
        hooks.append(SubagentOutputMiddleware(profile.result_limits if profile else ResultLimits()))
    hooks = [item for item in hooks if item.name != "context"] + [item for item in hooks if item.name == "context"]
    return AgentEngine(model=model, dispatcher=ToolDispatcher(registry, gateway), checkpoints=checkpoints,
        middleware=[*hooks, InvocationIdentity()], system_prompt=prompt,
        response_schema=schema, max_model_calls=12 if role == "subagent" else 40,
        max_tool_calls=20 if role == "subagent" else 60, input_source=input_source,
        completion_checks=[c.check_delivery for c in capabilities if program_completion and c.name == 'ptc'],
        completion_tools={'execute_code'} if program_completion else ())


from .capabilities.planning.middleware import PlanningMiddleware, LocalPlanningMiddleware
from .capabilities.subagent.middleware import SubagentMiddleware
from finance_multiagent.harness.tools.adapter import ToolOperations

def configured_capabilities(source, role, *, profile=None, ptc_runtime=None, skill_validator=None, completion_schema=None):
    available = {tool.name: tool for tool in source()}
    service = ToolOperations(source, skill_validator)
    capabilities, owned = [], set()
    if role == "main":
        if "write_todos" in available:
            capabilities.append(PlanningMiddleware(service, schema=available["write_todos"].schema))
            owned.add("write_todos")
        if {"agent_dispatch", "agent_wait"} <= available.keys():
            capability = SubagentMiddleware(service, dispatch_schema=available["agent_dispatch"].schema,
                                            wait_schema=available["agent_wait"].schema)
            # Compatibility aliases use exactly the same service and gateway.
            capability.tools += tuple(ToolSpec(old, available[old].description, available[old].schema, handler,
                                                resource_policy="application")
                                      for old, handler in [("agent_dispatch", capability.dispatch), ("agent_wait", capability.wait)])
            capabilities.append(capability)
            owned.update({"agent_dispatch", "agent_wait"})
    elif profile is None or profile.planning == "local":
        capabilities.append(LocalPlanningMiddleware())
    if {"skill_search", "skill_load"} <= available.keys() and (profile is None or profile.skills):
        from .capabilities.skills.middleware import SkillsMiddleware
        capabilities.append(SkillsMiddleware(service, {name: available[name].schema for name in ("skill_search", "skill_load")}))
        owned.update({"skill_search", "skill_load"})
    if profile is not None and profile.ptc:
        if ptc_runtime is None:
            raise ValueError("PTC capability requires a program runtime")
        from .capabilities.ptc.middleware import PTCMiddleware
        capabilities.append(PTCMiddleware(ptc_runtime, completion_schema=completion_schema))
        owned.add("execute_code")
    return capabilities, owned

