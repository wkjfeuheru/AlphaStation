"""Frozen modeling scripts, result.json ingest, and host-side valuation composition."""

from __future__ import annotations

import builtins
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from types import ModuleType

from ..core.domain import DomainError
from finance_multiagent.services import skills

PACK_SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "financial_modeling"
    / "scripts"
)


def script_entries(bundle):
    files = (bundle.manifest or {}).get("files") or {}
    return {path: digest for path, digest in files.items() if path.startswith("scripts/")}


def materialize_items(bundle, binding):
    items = ["SKILL.md"]
    if binding:
        items.extend(r["path"] for r in binding.get("loaded_references") or [])
    items.extend(sorted(script_entries(bundle)))
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def validate_result(doc):
    if not isinstance(doc, dict) or doc.get("schema_version") != 2:
        raise DomainError("output_contract_violation", "result.json 须为 schema_version=2")
    metrics = doc.get("metrics")
    if not isinstance(metrics, list):
        raise DomainError("output_contract_violation", "result.json 缺少 metrics")
    for item in metrics:
        if not isinstance(item, dict) or "key" not in item or "value" not in item:
            raise DomainError("output_contract_violation", "指标缺少 key/value")
        if item.get("value") in {"NaN", "Infinity", "-Infinity"}:
            raise DomainError("output_contract_violation", "指标不能为非有限值")
    return doc


def fetch_result_json(workspace_id, output_dir):
    import httpx

    rel = f"{output_dir}/result.json"
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds="/broker/service.sock"), timeout=20) as client:
            res = client.post("http://sandbox/file", json={"workspace": str(workspace_id), "path": rel})
            if res.status_code != 200:
                return None
            return validate_result(json.loads(res.content.decode("utf-8")))
    except (httpx.HTTPError, ValueError, DomainError):
        return None


def compose_valuation(facts, inputs=None, bundle=None, sandbox_results=None):
    from finance_multiagent.services.report_evidence import annual_multiple

    facts = list(facts or [])
    inputs = inputs or {}
    calculated, model = annual_multiple(facts)
    methods = []
    limitations = list(model.get("limitations") or [])
    if model.get("fact_ids"):
        methods.append({"method": "static_pe", "fact_ids": list(model["fact_ids"])})
    runtime = _ScriptRuntime(bundle)
    extra, extra_model, extra_limits = _optional_methods(facts, inputs, runtime)
    calculated.extend(extra)
    methods.extend(extra_model)
    limitations.extend(extra_limits)
    for doc in sandbox_results or []:
        sandbox_facts, sandbox_methods, sandbox_limits = _from_result(doc, facts, inputs)
        calculated.extend(sandbox_facts)
        methods.extend(sandbox_methods)
        limitations.extend(sandbox_limits)
    fact_ids = [item["fact_id"] for item in calculated]
    hashes = script_entries(bundle) if bundle is not None else {}
    model.update(
        methods=methods or [{"method": "static_pe", "fact_ids": []}],
        fact_ids=fact_ids,
        limitations=_unique(limitations or model.get("limitations") or []),
        bundle_fingerprint=None if bundle is None else bundle.fingerprint,
        script_hashes=hashes,
    )
    if not fact_ids and not any(item.get("method") != "static_pe" for item in methods):
        model.setdefault("limitations", ["未取得贴现参数或同口径可比公司时，不能推导目标价格。"])
    return calculated, model


def _optional_methods(facts, inputs, runtime):
    extra, methods, limits = [], [], []
    dcf = inputs.get("dcf")
    if isinstance(dcf, dict):
        try:
            values = _run_script(runtime, "dcf", "calculate", **dcf)
            extra.extend(_metric_facts(values, "dcf", facts, inputs))
            methods.append({"method": "dcf", "fact_ids": [item["fact_id"] for item in extra[-len(values) :]]})
        except DomainError as error:
            if error.code == "skill_bundle_unavailable":
                raise
            limits.append("DCF 未发布：" + str(error))
        except Exception as error:
            limits.append("DCF 未发布：" + str(error))
    else:
        limits.append("未提供显式贴现现金流假设，DCF 不入报告。")
    comps = inputs.get("comps")
    if isinstance(comps, dict):
        try:
            table = _run_script(runtime, "comparison", "calculate", **comps)
            extra.append(
                {
                    "fact_id": "comps_table",
                    "metric": "comps",
                    "value": json.dumps(table, ensure_ascii=False),
                    "unit": "表",
                    **_identity(facts, inputs),
                }
            )
            methods.append({"method": "comps", "fact_ids": ["comps_table"]})
        except DomainError as error:
            if error.code == "skill_bundle_unavailable":
                raise
            limits.append("可比估值未发布：" + str(error))
        except Exception as error:
            limits.append("可比估值未发布：" + str(error))
    else:
        limits.append("未提供同口径可比公司名单，可比估值不入报告。")
    return extra, methods, limits


def _from_result(doc, facts, inputs):
    extra, methods, limits = [], [], []
    try:
        validate_result(doc)
    except DomainError as error:
        return extra, methods, [error.message]
    method = (doc.get("assumptions") or {}).get("method") or "model"
    for item in doc.get("metrics") or []:
        extra.append(
            {
                "fact_id": str(item["key"]),
                "metric": str(item["key"]),
                "value": str(item["value"]),
                "unit": item.get("unit") or "",
                **_identity(facts, inputs),
            }
        )
    if extra:
        methods.append({"method": method, "fact_ids": [item["fact_id"] for item in extra]})
    limits.extend(doc.get("limitations") or [])
    return extra, methods, limits


def _metric_facts(values, prefix, facts, inputs):
    rows = []
    for key, value in values.items():
        rows.append(
            {
                "fact_id": f"{prefix}_{key}",
                "metric": f"{prefix}_{key}",
                "value": str(value),
                "unit": "元" if "value" in key or key.endswith("value") else "",
                **_identity(facts, inputs),
            }
        )
    return rows


def _identity(facts, inputs):
    sample = next((item for item in facts if item.get("ticker")), {})
    return {
        "ticker": sample.get("ticker") or inputs.get("ticker"),
        "as_of": sample.get("as_of") or inputs.get("as_of"),
        "currency": sample.get("currency") or "CNY",
        "request_id": sample.get("request_id") or "model",
        "operation": "model_script",
    }


class _ScriptRuntime:
    def __init__(self, bundle):
        self.bundle = bundle
        self.files = (bundle.manifest or {}).get("files") or {} if bundle is not None else {}
        self.modules = {}

    def load(self, name):
        if name in self.modules:
            return self.modules[name]
        if self.bundle is not None and f"scripts/{name}.py" not in self.files:
            raise DomainError("skill_bundle_unavailable", "技能脚本缺失")
        module = ModuleType(f"fma_modeling_{name}")
        module.__file__ = (
            f"bundle://{self.bundle.fingerprint}/scripts/{name}.py"
            if self.bundle is not None
            else str(PACK_SCRIPTS / f"{name}.py")
        )
        module.__package__ = ""
        module.__dict__["__builtins__"] = {**builtins.__dict__, "__import__": self._import}
        self.modules[name] = module
        try:
            exec(compile(self._source(name), module.__file__, "exec"), module.__dict__)
        except Exception as error:
            self.modules.pop(name, None)
            if self.bundle is not None:
                raise DomainError("skill_bundle_unavailable", "技能脚本无法加载") from error
            raise
        return module

    def _source(self, name):
        if self.bundle is None:
            return (PACK_SCRIPTS / f"{name}.py").read_bytes()
        try:
            return skills.read_file(self.bundle, f"scripts/{name}.py")
        except DomainError as error:
            if error.code == "skill_bundle_unavailable":
                raise
            raise DomainError("skill_bundle_unavailable", "技能脚本不可读") from error
        except Exception as error:
            raise DomainError("skill_bundle_unavailable", "技能脚本不可读") from error

    def _import(self, name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0:
            base = name.split(".")[0]
            if self.bundle is not None:
                if f"scripts/{base}.py" in self.files:
                    return self.load(base)
                if (PACK_SCRIPTS / f"{base}.py").is_file():
                    raise ImportError(base)
            elif (PACK_SCRIPTS / f"{base}.py").is_file():
                return self.load(base)
        return builtins.__import__(name, globals, locals, fromlist, level)


def _run_script(runtime, module_name, func_name, **kwargs):
    module = runtime.load(module_name)
    fn = getattr(module, func_name)
    return fn(**kwargs)


def _unique(items):
    seen, result = set(), []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def sha256_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def decimal_text(value):
    return format(Decimal(value), "f")
