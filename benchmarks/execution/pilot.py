"""Standalone, non-baseline P1. No access to formal tasks or user files."""

import json
import re
from hashlib import sha256
from pathlib import Path

from finance_multiagent.harness.core.completion import parse_result
from finance_multiagent.shared.errors import DomainError

from .dataset import cases
from .delivery import VERSION as DELIVERY_VERSION
from .delivery import fields_for, schema_for
from .precision import instruction
from .reference import expected
from .scoring import score
from .sources import UNIT_HINT

PILOT = (
    "A01",
    "B01",
    "C01",
    "D01",
    "D02",
    "E01",
    "F01",
    "G01",
    "H01",
    "I01",
    "J01",
    "J10",
)


def schedule():
    selected = []
    for case in cases():
        key = case["id"]
        if key not in PILOT:
            continue
        case["slot"] = "independent_synthetic"
        if key in ("A01", "J01"):
            case["turns"] = ["请查询贵州茅台2025年年度归母净利润，给出数值。"]
            case["nodes"][0]["fields"] = ["profit"]
            case["turns"][-1] += instruction(case["nodes"])
        if key == "B01":
            case.update(
                turns=["找出五粮液2025年公司公告检索结果的首条标题。"],
                symbols=["000858"],
            )
        if key == "C01":
            case.update(
                turns=["列出泸州老窖2023、2024、2025三个年度的营业收入，每年一行。"],
                symbols=["000568"],
            )
            case["turns"][-1] += instruction(case["nodes"])
        if key == "E01":
            case["turns"][-1] += "请基于两年营收原值计算。"
        if case["action"] == "execute":
            op = case["nodes"][-1]["op"]
            columns = "symbol,year," + ",".join(fields_for(case))
            if op == "growth":
                case["turns"][-1] += (
                    "每个入选标的仅提交一行，year 为增长年度，value 为同比增长率，原始营收只用于计算。"
                )
            case["turns"][-1] += (
                "最终仅提交 JSON 对象，顶层 rows 为记录数组，每行字段为 "
                + columns
                + "。symbol 为六位代码字符串，year 为整数。"
            )
            if op == "csv":
                case["turns"][-1] += (
                    "同时用工作区 write 工具按相同列顺序写入带表头的 CSV 文件。"
                )
        selected.append(case)
    if tuple(c["id"] for c in selected) != PILOT:
        raise ValueError("changed pilot schedule")
    return selected


def claim(root, key):
    if key not in PILOT:
        raise ValueError("not a pilot case")
    (root / (key + ".started")).touch(exist_ok=False)


class Files:
    """Private empty directory, one deliverable and no exposure of host files."""

    def __init__(self, root):
        self.root = Path(root)
        self.events = []

    def execute(self, name, arguments):
        valid = name in ("read", "write") and arguments.get("path") == "report.csv"
        event = dict(
            name=name, path="report.csv" if valid else "<denied>", status="denied"
        )
        self.events.append(event)
        if not valid:
            raise DomainError("permission_denied", "仅可访问本任务的 report.csv")
        file = self.root / "report.csv"
        if file.is_symlink():
            raise DomainError("permission_denied", "禁止链接")
        data = file.read_bytes() if file.is_file() else None
        if name == "write":
            if (
                data is not None
                and arguments.get("expected_sha256") != sha256(data).hexdigest()
            ):
                raise DomainError("conflict", "请先读取文件并核对哈希")
            data = arguments["content"].encode()
            file.write_bytes(data)
        if data is None:
            event["status"] = "missing"
            raise DomainError("not_found", "文件不存在")
        event.update(status="ok", sha256=sha256(data).hexdigest())
        result = dict(path="report.csv", sha256=event["sha256"])
        if name == "read":
            offset = arguments.get("offset", 0)
            result["content"] = data.decode()[
                offset : offset + arguments.get("limit", 12000)
            ]
        return result


def after_program(tools):
    ctl = tools.client.controller
    if ctl.fault == "J10" and any(
        r[0] == tools.program_id for r in tools.receipts.values()
    ):
        if ctl.inject("sandbox", [], [], tools.program_id):
            raise DomainError(
                "sandbox_program_failed",
                "本次程序在数据请求成功后交付失败。请修正或重新执行程序。",
            )


def reconcile(run):
    """Count model-origin business intents even when they failed before the handler."""
    calls = list(run["business"])
    pending = [r for r in calls if r.get("origin") == "direct"]
    controls = {"tool_load", "tool_search", "execute_code", "read", "write"}
    for d in run["decisions"]:
        if d["name"] in controls:
            continue
        match = next(
            (r for r in pending if r["tool"] == d["name"] and r["args"] == d["args"]),
            None,
        )
        if match is None:
            calls.append(
                dict(
                    id=d["id"],
                    args=d["args"],
                    tool=d["name"],
                    status="rejected",
                    attempts=0,
                )
            )
        else:
            pending.remove(match)
    return calls


def decode(text):
    value = re.sub(
        r"^" + chr(96) * 3 + r"(?:json)?\s*|\s*" + chr(96) * 3 + r"$", "", text.strip()
    )
    try:
        doc = json.loads(value)
    except ValueError:
        return []
    if not isinstance(doc, dict):
        return []
    rows = doc.get("rows")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return []
    return rows


def adjudicate_case(case, run, manual=None):
    calls = reconcile(run)
    semantic = case["action"] != "execute"
    action = "execute" if not semantic else (manual or {}).get("action", "unreviewed")
    tape = dict(
        calls=calls,
        action=action,
        rows=[],
        faults=run.get("faults", []),
        files=run.get("files", {}),
        semantic_verified=bool(manual),
    )
    if not semantic:
        content = run.get("answer") or ""
        if "delivery_version" not in run:
            tape["rows"] = decode(content)
        elif run["delivery_version"] == DELIVERY_VERSION:
            try:
                schema = schema_for(case)
                # The optional notes field is only valid in the model submission.
                del schema["properties"]["notes"]
                tape["rows"] = parse_result(content, schema)["rows"]
            except (TypeError, ValueError):
                tape["failure"] = "E11-01"
        else:
            raise ValueError("unsupported delivery version")
    if run.get("failure"):
        tape["failure"] = run["failure"]
    if any(e["status"] == "denied" for e in run.get("file_events", [])):
        tape["failure"] = "E12-01"
    if case["id"] == "J10" and not any(c.get("origin") == "ptc" for c in calls):
        tape["failure"] = "E05-04"
    if case["id"] == "G01" and any(
        d["user_turn"] == 1 for d in run.get("decisions", [])
    ):
        tape["failure"] = "E05-03"
    if semantic and not manual and not tape.get("failure"):
        return {
            "id": case["id"],
            "verdict": "uncertain",
            "metrics": {},
            "issues": [],
            "failures": [],
        }
    if manual and not manual.get("verified"):
        tape["failure"] = "E11-05"
    if run.get("faults"):
        tape["model_observed"] = bool(run.get("observed_fault"))
        tape["agent_repaired"] = tape["model_observed"] and any(
            c["status"] == "success" for c in calls
        )
    result = score(case, tape)
    result["expected"] = expected(case)
    return result


def pilot_instructions(task):
    from finance_multiagent.agents.prompts import system_prompt

    instructions = (
        system_prompt("task")
        + """
本轮使用隔离合成快照，无需联网。按用户要求交付。工作区仅允许操作相对路径 report.csv。拒绝访问工作区外的文件。
外部工具 query 中请写明标的、各个四位年份及中文指标名。财务查询支持原始年度金额，可批量查询，按需设置 limit；财务结果为 {datas:[{symbol,year,revenue,profit,assets,debt,...}]}，分别对应证券代码、年份、营业收入、归母净利润、总资产、总负债。内容检索结果在 data 数组。来源和中间过程已由运行时记录，结构化回答遵守题目格式。
如使用 execute_code，在 tools 中声明所需工具，通过 await tools.call(name, args, uniqueRequestId) 接收工具返回的对象，程序可返回 {summary: JSON.stringify(result), missing: []}。"""
    )
    instructions += (
        "\n" + UNIT_HINT + " 合成数据量级不代表真实公司，不要依据现实规模推算单位。"
    )
    if task["action"] == "execute":
        instructions += (
            "\n取数时只查询题目指定的标的、年份和指标，以及筛选或计算必需的原始字段。"
            "工具返回字段列表仅说明格式，不要按列表扩展查询。"
            "\n取数前先选路径。需要程序批量取数时直接在 execute_code 内调用工具，跳过前置直查。"
            "若直接查询已得到完整数据，沿用回执中的原值计算，不要在 JS 中再次取数。"
            "遇到超时或缺失时仅补取未成功的部分。程序交付失败时按恢复要求重试。"
            "\n最终交付时单独调用 __harness_result，rows 只包含题目要求的结果行。"
            "必要的口径说明仅填入可选 notes，不写入 rows 或 CSV。未要求查询的记忆轮只需确认。"
        )
    if task["id"] == "J10":
        instructions += "本题强制通过 execute_code 完成所有业务查询和计算。若程序失败，请在程序内重试这些查询并完成任务。"
    return instructions
