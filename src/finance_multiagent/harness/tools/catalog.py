"""Native tools are exposed only after loading their current contract."""
import hashlib
import json
import re

from finance_multiagent.harness.core.middleware import BaseMiddleware
from finance_multiagent.harness.core.contracts import ToolResult
from finance_multiagent.harness.tools.registry import ToolSpec
from finance_multiagent.harness.tools.registry import model_name

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.harness.tools.workspace import RESIDENT_TOOL_NAMES

CORE = RESIDENT_TOOL_NAMES
AUTO_LOAD_LIMIT = 3
SEARCH_LIMIT = 5
FALLBACK_LIMIT = 3
DESCRIPTION_LIMIT = 80
GENERIC_TERMS = frozenset({"query", "data", "search", "tool", "tools", "查询", "搜索", "数据", "工具", "检索"})
DISCOVERY = frozenset({"tool_search", "tool_load", "skill_search", "skill_load", "load_skill"})


def contract(tool):
    if tool.trusted_spec is not None:
        return tool.trusted_spec.fingerprint
    return hashlib.sha256(json.dumps({"name": tool.name, "schema": tool.schema,
                                     "description": tool.description}, sort_keys=True).encode()).hexdigest()


class ToolCatalog:
    def __init__(self, source, *, eligible=None):
        self.source, self.eligible = source, eligible

    def entries(self):
        entries = {}
        for tool in self.source():
            if self.eligible is not None and not self.eligible(tool):
                continue
            name = model_name(tool.name)
            if name in entries:
                raise DomainError("contract_violation", "工具名称冲突：" + name)
            entries[name] = tool
        return entries

    def load(self, name):
        selected = self.entries().get(model_name(name))
        if selected is None:
            raise DomainError("permission_denied", "工具未授权或已撤回")
        return {"name": model_name(selected.name), "qualified_name": selected.name,
                "description": selected.description,
                **({'output_schema': selected.trusted_spec.output_schema}
                   if selected.trusted_spec and selected.trusted_spec.output_schema is not None else {}),
                "schema": selected.schema, "fingerprint": contract(selected),
                "caller_modes": sorted(selected.trusted_spec.caller_modes) if selected.trusted_spec else ["direct"]}

    def visible(self, state):
        loaded = state.get("loaded_tools", {})
        return [self.alias(name, tool) for name, tool in self.entries().items()
                if name in CORE or name in DISCOVERY or (name in loaded and loaded[name] == contract(tool))]

    def resolve(self, name, state):
        tool = next((tool for tool in self.visible(state) if tool.name == name), None)
        if tool is None:
            raise DomainError("permission_denied", "工具尚未加载、已撤权或契约已变化")
        return tool

    @staticmethod
    def alias(name, tool):
        return ToolCall(name, tool.description, tool.schema, tool.invoke,
                        emits_own_result=tool.emits_own_result, receipt_policy=tool.receipt_policy,
                        qualified_name=tool.qualified_name, trusted_spec=tool.trusted_spec)


class ToolSet(list):
    """A live tool provider; the registry refreshes its authorization surface per call."""
    def __init__(self, tools, *, refresh=None, on_load=None):
        super().__init__(tools)
        self.refresh, self.on_load = refresh, on_load


class DynamicTools(BaseMiddleware):
    name = "tool_catalog"

    def __init__(self, source, *, on_load=None, eligible=None, preload_tools=(), search_hints=None):
        self.catalog, self.on_load = ToolCatalog(source, eligible=eligible), on_load
        self.search_hints = search_hints
        self.preload_tools = tuple(dict.fromkeys(model_name(n) for n in preload_tools))
        self.loaded = {}
        self.tools = (
            ToolSpec("tool_search", "搜索工具和角色，自动加载匹配工具。未加载时用确切 name 再搜索。", {
                "type": "object", "properties": {"query": {"type": "string", "maxLength": 300}},
                "additionalProperties": False}, self.search, read_only=True),
        )

    async def before_agent(self, state, context):
        self.loaded = dict(state["capability_state"].get(self.name, {}).get("loaded_tools", {}))

    async def before_model(self, state, context):
        await self.before_agent(state, context)
        if not self.preload_tools:
            return None
        previous = self.loaded.copy()
        entries = self.catalog.entries()
        for name in self.preload_tools:
            tool = entries.get(name)
            if not tool or not self._allowed(name, tool.name, context.run) or name in DISCOVERY:
                self.loaded.pop(name, None)
                continue
            fingerprint = contract(tool)
            if self.loaded.get(name) != fingerprint:
                try:
                    grant = self._resolve(name, context, expected=fingerprint)
                except DomainError as error:
                    if error.code != "permission_denied":
                        raise
                    self.loaded.pop(name, None)
                    continue
                self._commit_grants({name: grant["fingerprint"]})
        if self.loaded != previous:
            return {'loaded_tools': self.loaded}

    def visible(self):
        return [tool for tool in self.catalog.visible({"loaded_tools": self.loaded})
                if tool.name not in {"tool_search", "tool_load"}]

    @staticmethod
    def _allowed(name, qualified_name, run):
        aliases = {name, qualified_name}
        return bool(aliases.intersection(run.allowed_tools) and not aliases.intersection(run.denied_tools))

    def search(self, args, context):
        raw = args.get("query", "").strip()
        query = raw.casefold()
        entries = self.catalog.entries()
        terms = set(re.findall(r'[^\W_]+', query, re.UNICODE)) - GENERIC_TERMS
        hints = self.search_hints(query) if self.search_hints and query else {}
        candidates = [(key, item) for key, item in entries.items()
                      if key not in DISCOVERY and self._allowed(key, item.name, context.run)]

        def score(pair):
            key, item = pair
            text = (key + ' ' + item.name + ' ' + item.description).casefold()
            return sum(term in text for term in terms)

        exact = [(key, item) for key, item in candidates if raw in (key, item.name)]
        # Filter against authorized candidates before using domain hints. A generic
        # query such as "query" must not activate unrelated connectors.
        targeted = [pair for pair in candidates if hints.get(pair[0])]
        matches = exact or sorted(targeted or (pair for pair in candidates if score(pair)),
                                  key=lambda pair: (-hints.get(pair[0], 0), -score(pair), pair[0]))
        fallback = bool(query and not matches)
        # Return a bounded authorized catalog on no match, rather than invite name guessing.
        if not matches:
            matches = sorted(candidates, key=lambda pair: pair[0])[:FALLBACK_LIMIT]
        result = []
        ptc = "execute_code" in context.run.allowed_tools and "execute_code" not in context.run.denied_tools
        remaining = AUTO_LOAD_LIMIT if query and not fallback else 0
        grants = {}
        for key, item in matches[:SEARCH_LIMIT]:
            modes = sorted(item.trusted_spec.caller_modes) if item.trusted_spec else ["direct"]
            loaded = key in CORE or self.loaded.get(key) == contract(item)
            if remaining and key not in CORE and ("direct" in modes or (ptc and "ptc" in modes)):
                remaining -= 1
                if not loaded:
                    try:
                        grant = self._resolve(key, context, expected=contract(item))
                    except DomainError as error:
                        if error.code != "permission_denied":
                            raise
                        # The live provider can revoke a candidate between lookup and load.
                        continue
                    grants[key] = grant["fingerprint"]
                    loaded = True
            row = {"name": key, "qualified_name": item.name, "description": item.description[:DESCRIPTION_LIMIT],
                   "match_kind": "catalog_fallback" if fallback else "query", "loaded": loaded,
                   "caller_modes": modes, "ptc_available": ptc and "ptc" in modes}
            # Direct input schemas already travel in the next request's tools array.
            if query and not fallback and loaded and "direct" not in modes:
                row["schema"] = item.schema
            if query and not fallback and loaded and item.trusted_spec and item.trusted_spec.output_schema is not None:
                row["output_schema"] = item.trusted_spec.output_schema
            result.append(row)
        if "tool_search" in entries:
            extra = entries["tool_search"].call_with_fields(**args)
            extra = json.loads(extra) if isinstance(extra, str) else extra
            if isinstance(extra, list):
                roles = [item for item in extra if item.get("kind") == "role"]
                result.extend(roles[:SEARCH_LIMIT])
        return ToolResult(content=result, state_delta=self._commit_grants(grants))

    def _resolve(self, name, context, *, expected=None):
        result = self.catalog.load(name)
        run = context.run
        if (not self._allowed(result["name"], result["qualified_name"], run)
                or (expected is not None and result["fingerprint"] != expected)):
            raise DomainError("permission_denied", "工具未授权或契约已变化")
        result["ptc_available"] = ("ptc" in result["caller_modes"] and "execute_code" in run.allowed_tools
                                   and "execute_code" not in run.denied_tools)
        if self.on_load and result["qualified_name"] not in CORE:
            receipt = self.on_load(result["qualified_name"])
            receipt = json.loads(receipt) if isinstance(receipt, str) else receipt
            if isinstance(receipt, dict) and receipt.get("error"):
                raise DomainError(receipt["error"], receipt.get("message", "工具加载失败"))
        return result

    def _commit_grants(self, grants):
        if not grants:
            return {}
        self.loaded = {**self.loaded, **grants}
        return {self.name: {"loaded_tools": self.loaded}}

    def load(self, args, context):
        result = self._resolve(args["name"], context)
        delta = self._commit_grants({result["name"]: result["fingerprint"]})
        return ToolResult(content=result, state_delta=delta)
