"""Verify skill bundles: package structure, output contracts, and live registry.

离线模式（默认）只读源码目录；加 --port 时连真实服务核对注册结果。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from finance_multiagent.application.delivery import contracts
from finance_multiagent.application.delivery import memo
from finance_multiagent.application.research import skill_bundles as skills  # noqa: E402

RESEARCH_PACKS = [
    "evidence_research",
    "financial_analysis",
    "macro_research",
    "industry_research",
    "company_research",
]
ALL_PACKS = [*RESEARCH_PACKS, "research_review", "financial_modeling", "report_comment"]
VERSION = {"financial_analysis": "1.0.4", "financial_modeling": "1.1.3", "report_comment": "0.3.2",
           "evidence_research": "1.0.2", "industry_research": "1.0.2", "research_review": "1.0.2"}
LEGACY = {"financial_modeling", "report_comment"}


def read_pack(name):
    directory = skills.PACK_ROOT / name
    assert directory.is_dir(), f"缺少技能包目录 {name}"
    return {
        p.relative_to(directory).as_posix(): p.read_text(encoding="utf-8")
        for p in directory.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix in {".md", ".yaml"}
    }


def frontmatter(text):
    assert text.startswith("---"), "SKILL.md 缺少 frontmatter"
    fields = {}
    for line in text.split("---", 2)[1].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


def offline():
    for name in ALL_PACKS:
        files = read_pack(name)
        assert "SKILL.md" in files, f"{name} 缺少 SKILL.md"
        header = frontmatter(files["SKILL.md"])
        assert header.get("name") == name, f"{name} frontmatter name 不一致"
        expected = VERSION.get(name, "1.0.1")
        assert header.get("version") == expected, f"{name} 版本应为 {expected}，实际 {header.get('version')}"
        assert set(header) <= {"name", "description", "version", "allowed-tools"}, f"{name} frontmatter 字段越界"
        refs = [p for p in files if p.startswith("references/") and p.endswith(".md")]
        assert len(refs) >= 2, f"{name} 至少需要两个参考文件"
        for path in refs:
            assert files[path].startswith("# "), f"{path} 需以一级标题开始"
            assert len(files[path]) > 200, f"{path} 内容过短"
    print(f"PASS S1 {len(ALL_PACKS)} 个技能包结构完整（SKILL.md + >=2 references，frontmatter 合法）")

    files, version, header = skills.pack_files("financial_analysis")
    assert version == VERSION["financial_analysis"] and header["name"] == "financial_analysis"
    modeling_files, _, _ = skills.pack_files("financial_modeling")
    for path in ("scripts/growth.py", "scripts/ratios.py", "scripts/io_contract.py"):
        assert files[path] == modeling_files[path], f"{path} 发布内容不一致"
    print("PASS S2 financial_analysis 携带计算脚本，且与建模包副本一致")

    assert contracts.MEMO_SCHEMA["required"] == ["memo_type", "subject", "claims", "gaps", "posture"]
    assert contracts.port_properties("composite", ["memo"])["memo"] is contracts.MEMO_SCHEMA
    assert contracts.port_properties("review", ["verdict"], include_verdict=True)["verdict"] is contracts.VERDICT_SCHEMA
    sample = {
        "memo_type": "evidence_memo",
        "subject": {"scope": "ticker", "code": "600519.SH", "as_of": "2026-11-19"},
        "claims": [
            {
                "id": "ev_1",
                "topic": "financials",
                "statement": "营业收入 100 亿元 [MKT]",
                "evidence_refs": ["prv:req_01"],
                "confidence": "high",
            }
        ],
        "gaps": [],
        "posture": "review-ready",
    }
    memo.validate(sample, bundle="evidence_research")
    imported = json.loads(json.dumps(sample, ensure_ascii=False))
    imported["memo_type"] = "custom_memo"
    imported["claims"][0]["topic"] = "custom_topic"
    memo.validate(imported, bundle="user_imported_bundle")
    contracts.require_verdict({"status": "pass", "findings": []})
    print("PASS S3 契约由代码定义：Memo/Verdict schema 生效，导入包仅做结构校验")


def online(port):
    import httpx

    with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=20, trust_env=False) as client:
        items = client.get("/skills", params={"limit": 50}).raise_for_status().json()["items"]
        names = {item["name"] for item in items}
        missing = set(ALL_PACKS) - names
        assert not missing, f"注册缺失：{sorted(missing)}"

        for name in ALL_PACKS:
            item = client.get(f"/skills/{name}").raise_for_status().json()
            expected = VERSION.get(name, "1.0.1")
            assert item["version"] == expected, f"{name} 版本错误：{item['version']}"
            assert item["adapter"] == ("legacy" if name in LEGACY else "native"), f"{name} 适配器标记错误"
            assert len(item["references"]) >= 2, f"{name} 参考目录卡不足"
            raw = client.get(
                f"/skills/{name}/versions/{item['fingerprint']}/files/SKILL.md"
            ).raise_for_status().text
            assert raw.startswith("---") and f"name: {name}" in raw, f"{name} SKILL.md 下载内容不符"
            assert "```json" not in raw, f"{name} 仍内嵌交付契约"
    print(f"PASS S4 线网注册核对：{len(ALL_PACKS)} 个技能包版本、适配器、参考卡与 SKILL.md 内容一致")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="已运行服务的端口；省略则只做离线校验")
    args = parser.parse_args()
    offline()
    if args.port:
        online(args.port)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
