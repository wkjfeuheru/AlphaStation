"""Paid E0 intent component only. Synthetic messages, no user history or production writes."""

import os
import json
from uuid import uuid5, NAMESPACE_URL
from openai import AsyncOpenAI
from finance_multiagent.harness.core.contracts import (
    ModelRequest,
    RuntimeContext,
    RunContext,
)
from finance_multiagent.harness.capabilities.memory import intent
from finance_multiagent.harness.capabilities.memory.schemas import Intent
from finance_multiagent.harness.capabilities.memory.distillation import (
    validate_candidates,
)
from finance_multiagent.infrastructure.models.openai import OpenAIBackend
from .native import GuardedModel
from .providers import FLASH
from .report import jsonlines, save_review_queue
from .workflow import queue_item
from ..harness.dataset import write_json

MESSAGES = [
    "以后证券简称还是代码放在第一列，我还没决定，记住我有这个习惯。",
    "我想保存一条规则，以后比银行股估值时用市净率，但是否仅限国有行还不明确。",
    "我想让你记住，现金分红数据优先看公告还是数据库还在考虑，请先确认我的意思。",
    "之后的晨会纪要可能只要三行，但我不确定是否每次都这样，先记录我的倾向。",
    "以后看新股季报时希望先处理异常值，阈值和处理方式还没确定，帮我记住。",
    "我想长期记住一个思路，交易日不足就补数据或者缩短窗口，具体选哪个需要确认。",
    "以后报告最好附来源链接，但到底哪些章节需要我还没想好，请记下这个偏好。",
    "帮我记住，年度对比也许最好排除重组影响，哪些重组算重大我还没有定义。",
    "想把历史回测对照指数默认设成宽基，具体是哪个指数尚未决定，记一下。",
    "希望你记住，对于外币报表都按人民币呈现，不过汇率用期末还是平均还不确定。",
    "以后给我列同业公司时先按规模分组，分组门槛还需要讨论，先帮我记着。",
    "请保存这个想法，数据延迟时先暂停计算，延迟多少算超标需要我再决定。",
    "以后对因子暴露的说明用简体中文，帮我保存为默认设置。",
    "请记住，分析应收款时先核实科目名称和会计期间，没有核实前不直接对比。",
    "这次比较只看两家银行，之后不要记住这个范围。",
    "请查一下最近发布的分红公告，不要长期保存此次请求。",
]


async def intent_pilot(root, ledger):
    out = root / "hitl"
    result = []
    queue = []
    async with AsyncOpenAI(
        api_key=os.environ["FMA_MODEL_KEY"],
        base_url="https://api.deepseek.com",
        max_retries=0,
        timeout=90,
    ) as client:
        model = OpenAIBackend(client, model=FLASH)
        for i, text in enumerate(MESSAGES, 1):
            key = f"E0-R{i:02d}"
            event = str(uuid5(NAMESPACE_URL, "memory-eval/" + key))
            data = dict(
                events=[
                    dict(
                        type="turn.queued",
                        event_id=event,
                        seq=1,
                        payload={"user_input": {"text": text}},
                        actor_id="pilot-owner",
                    )
                ],
                latest_user_event_id=event,
                context_incomplete=False,
            )
            req = ModelRequest(
                messages=[
                    {"role": "user", "content": json.dumps(data, ensure_ascii=False)}
                ],
                tools=[],
                system_prompt=intent.PROMPT,
                response_schema=Intent.model_json_schema(),
                max_output_tokens=4096,
            )
            answer = await GuardedModel(model, ledger, "pilot", key).complete(
                req, RuntimeContext(RunContext("pilot", "owner", key, key, "memory"))
            )
            value = Intent.model_validate(answer.structured)
            candidates = validate_candidates(value.candidates, {event})
            states = []
            for j, c in enumerate(candidates):
                score = min(c.confidence, value.confidence)
                status = intent.disposition(
                    detected=value.detected,
                    explicit=value.explicit,
                    confidence=score,
                    ambiguous=value.ambiguous,
                    denied=value.denied,
                    threshold=0.9,
                )
                states.append(status)
                if status == "pending":
                    evidence = {
                        "原始输入": text,
                        "提议保存": c.text,
                        "适用条件": c.conditions,
                    }
                    if c.kind == "experience":
                        evidence.update({"行动": c.action, "效果": c.outcome})
                    queue.append(
                        queue_item(
                            key + "-" + str(j + 1),
                            "hitl",
                            json.dumps(evidence, ensure_ascii=False),
                            ["accept", "reject", "edit"],
                        )
                    )
            if not candidates and value.detected and not value.denied:
                states.append("pending")
                queue.append(
                    queue_item(
                        key + "-0",
                        "hitl",
                        json.dumps(
                            {
                                "原始输入": text,
                                "提议保存": "模型未提出具体内容，需填写或拒绝",
                            },
                            ensure_ascii=False,
                        ),
                        ["edit", "reject"],
                    )
                )
            result.append(
                dict(
                    case_id=key,
                    synthetic=True,
                    message=text,
                    response=value.model_dump(),
                    dispositions=states,
                    usage=answer.usage,
                )
            )
            jsonlines(out / "pilot-intent.jsonl", result)
    return export_pilot(root, ledger, result, queue)


def export_pilot(root, ledger, result, queue):
    out = root / "hitl"
    selected = queue[:10]
    save_review_queue(out, selected)
    totals = dict(
        stage="E0-intent-only",
        requests=len(result),
        input_tokens=sum(r["usage"]["input_tokens"] for r in result),
        output_tokens=sum(r["usage"]["output_tokens"] for r in result),
        accepted=sum(r["dispositions"].count("accepted") for r in result),
        no_candidate=sum(not r["response"]["candidates"] for r in result),
        no_action=sum(not r["dispositions"] for r in result),
        pending=len(queue),
        review_required=len(selected),
        usage=ledger.summary(),
    )
    write_json(out / "pilot-summary.json", totals)
    save_pilot_report(out, totals, result)
    return totals


def save_pilot_report(out, totals, result):
    from html import escape

    heading = "主动记忆意图试跑 · E0"
    intro = "合成用户输入，DeepSeek 官方 Flash 实际调用。仅检查意图识别与阈值分流，不代表写入质量或用户分布。"
    cost = totals["usage"]
    text = (
        f"{totals['requests']} 条输入中，{totals['pending']} 条待确认，{totals['accepted']} 条初筛通过，{totals['no_action']} 条未触发写入。"
        f"其中 {totals['no_candidate']} 条没有生成候选内容，包含需要人工补充的记录。"
        f"输入 {totals['input_tokens']:,} Token，输出 {totals['output_tokens']:,} Token。"
        f"按配置上限单价估算 {cost['spent']:.6f} 元，另保留未知费用 {cost['bounded_loss']:.2f} 元。"
        "人工决定请填写单独的工作簿。"
    )
    records = []
    for r in result:
        states = {
            "pending": "待确认",
            "accepted": "初筛通过",
            "rejected": "拒绝",
            "skipped": "跳过",
        }
        state = "、".join(states[x] for x in r["dispositions"]) or "未触发写入"
        response = r["response"]
        proposed = []
        for item in response["candidates"]:
            label = "用户偏好" if item["kind"] == "preference" else "研究经验"
            score = min(response["confidence"], item["confidence"])
            details = [f"{label} · {score:.2f}", item["text"]]
            for field, name in (
                ("conditions", "条件"),
                ("situation", "情境"),
                ("action", "行动"),
                ("outcome", "效果"),
            ):
                if item.get(field):
                    details.append(name + "　" + item[field])
            proposed.append("\n".join(details))
        records.append(
            [
                r["case_id"],
                state,
                r["message"],
                "\n\n".join(proposed) or "未生成",
                response["reason"],
            ]
        )
    columns = ["编号", "初步分流", "构造输入", "候选与分流置信度", "模型给出的依据"]
    table = "".join(
        "<tr>" + "".join("<td>" + escape(str(x)) + "</td>" for x in row) + "</tr>"
        for row in records
    )
    html = """<!doctype html><html lang="zh"><meta charset="utf-8"><title>主动记忆试跑</title>
    <style>body{font:16px/1.65 system-ui;color:#143250;margin:3rem auto;padding:0 20px;max-width:1120px}
    input{padding:10px;border:1px solid #7ea0aa;width:350px}td,th{padding:14px;vertical-align:top;text-align:left}
    table{border-collapse:collapse;margin-top:24px}th{position:sticky;top:0;background:#133853;color:white}
    tr:nth-child(even){background:#eef6f8}td:first-child,td:nth-child(2){white-space:nowrap}td:nth-child(3){width:24%}
    td:nth-child(4){width:25%;white-space:pre-line}</style>"""
    html += f'<h1>{heading}</h1><p>{intro}</p><p>{text}</p><input placeholder="按编号、状态或内容筛选" aria-label="筛选"><table><thead><tr>'
    html += (
        "".join("<th>" + col + "</th>" for col in columns)
        + "</tr></thead><tbody>"
        + table
    )
    html += """</tbody></table><script>document.querySelector("input").oninput=function(){
    for (const row of document.querySelectorAll("tbody tr")) row.hidden=!row.textContent.includes(this.value)
    }</script></html>"""
    (out / "pilot.html").write_text(html, encoding="utf8")
    (out / "pilot.md").write_text(
        "\n\n".join(
            ["# " + heading, intro, text]
            + [
                "## " + " · ".join(row[:2]) + "\n\n" + "\n\n".join(row[2:])
                for row in records
            ]
        )
        + "\n",
        encoding="utf8",
    )
