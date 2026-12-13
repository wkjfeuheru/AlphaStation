"""Build report Markdown from separately cited statements and typed numeric indicators."""

from decimal import Decimal
import json
import re

from finance_multiagent.application.runtime import run_agent
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.delivery.reports.evidence import METRICS
from finance_multiagent.application.delivery.reports.evidence import format_context
from finance_multiagent.application.delivery.reports.reports import GAP
from finance_multiagent.application.delivery.reports.reports import LIMITATIONS
from finance_multiagent.application.delivery.reports.reports import SECTIONS
from finance_multiagent.application.delivery.reports.reports import compile_report
from finance_multiagent.application.delivery.reports.reports import single_statement
from finance_multiagent.shared.errors import require


VALUATION_METHOD = "静态市盈率按最近披露的年度基本每股收益和行情快照计算。"
NARRATIVE_SECTIONS = {"盈利预测与假设", "风险提示", "数据来源与免责声明"}


def narrative(text, plan, facts):
    require(isinstance(text, str) and text.strip(), "submit_blocked", "章节正文为空")
    text = format_context(text.strip(), plan.inputs, facts)
    require(
        single_statement(text) and not text.startswith("#")
        and not re.search(r"\d|\{\{|period_end|request_id|fact_id|〔待核验〕", text),
        "submit_blocked",
        "每条定性陈述只能填一句，数字和日期由绑定字段生成。",
    )
    return text


def quantitative_notes(facts, valuation_ids, model=None):
    """Offer concise statements supported by the facts in a structured-only report."""
    first = {}
    for fact in facts:
        first.setdefault(fact["metric"], fact)
    notes = {section: {text: []} for section, text in LIMITATIONS.items()}
    observations = [
        ("财务分析", "净利润采用合并口径，归母净利润仅指归属于母公司股东的部分。",
         ("net_profit", "parent_holder_net_profit")),
        ("投资要点", "收入与营业利润可用于观察本期经营结果。", ("operating_income", "operating_profit")),
    ]
    change = first.get("price_change")
    if change:
        change_value = Decimal(change["value"])
        comparison = "高于" if change_value > 0 else "低于" if change_value < 0 else "等于"
        observations.append(("投资要点", f"行情快照中的最新成交价{comparison}前收盘价。", ("price_change",)))
    price, revenue = first.get("last_price"), first.get("operating_income")
    if price and revenue and price["as_of"] != revenue["as_of"]:
        observations.append(("风险提示", "该行情快照与财报披露的日期不同。", ("last_price", "operating_income")))
    for section, text, metrics in observations:
        if all(metric in first for metric in metrics):
            notes[section][text] = [first[metric]["fact_id"] for metric in metrics]
    methods = (model or {}).get("methods") or []
    valuation = {}
    labels = {
        "static_pe": VALUATION_METHOD,
        "dcf": "DCF 指标来自冻结模型产物，输入为计划中的显式假设。",
        "comps": "可比估值来自冻结模型产物及同口径名单。",
    }
    for item in methods:
        ids = item.get("fact_ids") or []
        if not ids:
            continue
        method = item.get("method") or "static_pe"
        text = labels.get(method, "估值指标来自冻结模型产物。")
        if str(method).startswith("ttm"):
            text = "滚动口径指标来自冻结模型产物，不得与静态市盈率混用。"
        valuation[text] = ids
    if valuation:
        notes["估值"] = valuation
    elif valuation_ids:
        notes["估值"] = {VALUATION_METHOD: valuation_ids}
    return notes


def author(plan, task, run, materials, stop, skill_text, *, system, budget=None):
    facts = [f for key, items in materials.items() if key.endswith("facts") for f in items]
    index = {f["fact_id"]: f for f in facts}
    evidence = materials.get("evidence") or []
    references = set(index) | {e["request_id"] for e in evidence}
    model = materials.get("valuation_model_artifact") or {}
    model_ids = model.get("fact_ids") or []
    model_inputs = set(model_ids) | set(model.get("input_fact_ids", []))
    names = [k for k in SECTIONS if k != "估值" or model_ids]
    notes = {} if any(v for k, v in materials.items() if k.endswith("memo")) else quantitative_notes(facts, model_ids, model)
    declaration = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "一句定性陈述。正文不写数字、证券代码或日期。"},
            "evidence_refs": {"type": "array", "items": {"type": "string", "enum": sorted(references)},
                              "minItems": 1, "uniqueItems": True},
        },
        "required": ["text", "evidence_refs"],
    }
    sections = {
        key: {
            "type": "object",
            "properties": {
                "body": (
                    {"type": "string", "enum": list(notes[key])} if notes
                    else {"type": "array", "items": declaration, "minItems": 0, "maxItems": 4}
                ),
                "indicators": {
                    "type": "array",
                    "items": {"type": "string", "enum": sorted(model_inputs if key == "估值" else index)},
                    "uniqueItems": True,
                    "minItems": 1 if key in {"财务分析", "估值"} else 0,
                    "maxItems": 0 if notes and key in NARRATIVE_SECTIONS else 4,
                },
            },
            "required": ["body", "indicators"],
        } for key in names
    }
    projected = [
        {"id": key, "指标": METRICS.get(f["metric"], f["metric"]), "已核对数值": str(f["value"]) + f["unit"]}
        for key, f in index.items()
    ]
    prompt = (
        "你是个股点评执笔人。严格按结构化输出契约选择解读和指标。"
        "如 body 为数组，每个元素只写一句陈述，并用 evidence_refs 绑定能支持该句的事实或来源。"
        "无证据时可留空，由系统填写该节的研究局限。正文不含数字、日期、证券代码、占位符或编号。"
        "未取得调查、同业对照或管理层披露时，不得声称市场份额或行业地位变化。"
        "勿把静态市盈率当作目标价格，勿把行情和财报当作同一时点。风险章节参考本次修订批注。\n"
        + json.dumps(
            {
                "标的": plan.inputs["ticker"],
                "研究目标": plan.title,
                "修订批注": task.brief.get("revision_feedback"),
                "指标": projected,
                "冻结来源": evidence,
                "研究材料": {k: v for k, v in materials.items() if k.endswith("memo")},
                "估值模型": model,
            },
            ensure_ascii=False,
        )
    )

    def invoke(properties, instructions, thread_key):
        return run_agent(
            mode="task", tools=[], checkpoint_thread=thread_key,
            output_schema={
                "title": "AuthorComment", "description": "为各章选择逐句引用和指标",
                "type": "object", "properties": properties, "required": list(properties),
            },
            prompt=system, user_text=skill_text + "\n" + instructions, on_token=lambda *_: None, should_stop=stop, budget=budget,
        )

    def body_lines(section, value):
        if notes:
            require(isinstance(value, str) and value in notes[section], "submit_blocked",
                    "章节解读超出结构化证据范围")
            chosen = [{"text": value, "evidence_refs": notes[section][value]}]
        else:
            require(isinstance(value, list) and len(value) <= 4, "submit_blocked", "章节陈述必须逐条提交")
            chosen = value
        lines = []
        for item in chosen:
            require(isinstance(item, dict), "submit_blocked", "定性陈述格式无效")
            text = narrative(item.get("text"), plan, facts)
            refs = item.get("evidence_refs")
            if notes and not refs and text == LIMITATIONS[section]:
                lines.append(text)
                continue
            require(isinstance(refs, list) and bool(refs)
                    and all(isinstance(ref, str) and ref in references for ref in refs),
                    "submit_blocked", "定性陈述缺少有效冻结引用")
            lines.append(text + "{{cite:" + ",".join(dict.fromkeys(refs)) + "}}")
        if lines:
            return lines
        if section == "估值":
            return [VALUATION_METHOD + "{{cite:" + ",".join(model_ids) + "}}"]
        return [LIMITATIONS[section]]

    def section_lines(section, row):
        require(isinstance(row, dict), "submit_blocked", "缺少有效的报告章节")
        lines = body_lines(section, row.get("body"))
        keys = [] if notes and section in NARRATIVE_SECTIONS else row.get("indicators")
        require(isinstance(keys, list) and len(keys) <= 4
                and all(isinstance(key, str) and key in index for key in keys)
                and (section not in {"财务分析", "估值"} or keys),
                "submit_blocked", "章节须引用实际存在的指标")
        if section == "估值":
            require(set(keys).intersection(model_ids) and set(keys) <= model_inputs,
                    "model_binding_mismatch", "估值章须引用本次模型的计算结果，可同时列示其输入")
        for key in dict.fromkeys(keys):
            fact = index[key]
            lines.append(f"- {METRICS.get(fact['metric'], fact['metric'])}：" + "{{fact:" + key + "}}")
        return lines

    thread_key = "task:" + str(run.id)
    answer, usage, checkpoint = invoke(sections, prompt, thread_key)
    draft = json.loads(answer)
    completed = {}
    for attempt in range(3):
        failures = {}
        for name in names:
            if name in completed:
                continue
            try:
                completed[name] = section_lines(name, draft.get(name))
            except DomainError as error:
                failures[name] = error.message
        if not failures:
            break
        require(attempt < 2, "submit_blocked", "章节提交失败：" + "；".join(f"{k}：{v}" for k, v in failures.items()))
        answer, used, checkpoint = invoke(
            {key: sections[key] for key in failures},
            prompt + "\n请重写这些章节：" + json.dumps(failures, ensure_ascii=False),
            f"{thread_key}:edit:{attempt}",
        )
        draft = json.loads(answer)
        usage = {key: usage.get(key, 0) + used.get(key, 0) for key in set(usage) | set(used)}

    markdown = "\n\n".join("## " + name + "\n" + "\n".join(completed.get(name, [GAP])) for name in SECTIONS)
    compile_report(markdown, facts, evidence=evidence)
    return json.dumps({"report": markdown}, ensure_ascii=False), usage, checkpoint
