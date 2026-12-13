"""Versioned, deterministic checks for the facts asserted by a research result."""
import re
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finance_multiagent.application.provenance.locators import locates_content
from finance_multiagent.application.research.contracts.validation import Binding


Purpose = Literal["internal_research", "external_publication", "investment_decision"]
Format = Literal["docx", "pdf", "csv", "xlsx"]
IDENTIFIER = r"^[a-zA-Z0-9_-]{1,64}$"
NUMBER = re.compile(r"(?<![a-zA-Z0-9_.])[+\-−]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?[%％]?")
CALCULATION_RULES = {f"decimal-{name}.v1": name for name in ("add", "subtract", "multiply", "divide", "mean", "percent_change")}
CALCULATION_RULES["decimal-sum.v1"] = "add"
CALCULATION_RULES["pstdev-binary64.v1"] = "population_deviation"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CalculationInput(Body):
    evidence_ref: str = Field(pattern=r"^ev_[0-9a-f]{32}$")
    field_id: str = Field(pattern=IDENTIFIER)


class Claim(Body):
    key: str = Field(pattern=IDENTIFIER)
    kind: Literal["fact", "calculation", "analysis"]
    text: str = Field(min_length=1, max_length=2000)
    value: str | None = Field(default=None, max_length=100)
    value_field: str | None = Field(default=None, pattern=IDENTIFIER)
    subject: str | None = Field(default=None, max_length=120)
    period: str | None = Field(default=None, max_length=120)
    unit: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=16)
    precision: int | None = Field(default=None, ge=0, le=12)
    evidence: list[str] = Field(default_factory=list, max_length=30)
    calculation: str | None = None
    calculation_rule: str | None = None
    calculation_inputs: list[str] = Field(default_factory=list, max_length=32)
    calculation_input_bindings: list[CalculationInput] = Field(default_factory=list, max_length=32)
    calculation_fields: dict[str, str] = Field(default_factory=dict, max_length=32)
    calculation_output: str | None = None
    calculation_output_field: str | None = Field(default=None, pattern=IDENTIFIER)
    critical: bool = False
    critical_reason: str | None = Field(default=None, max_length=500)
    evidence_requirements: list[str] = Field(default_factory=list, max_length=20)
    dependencies: list[str] = Field(default_factory=list, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=16)


class Section(Body):
    title: str = Field(min_length=1, max_length=120)
    text: str = Field(max_length=10000)
    claim_keys: list[str] = Field(default_factory=list, max_length=80)


class TableRow(Body):
    values: list[str] = Field(max_length=40)
    evidence: list[str] = Field(default_factory=list, max_length=30)
    claim_keys: list[str] = Field(default_factory=list, max_length=40)
    column_claims: dict[str, str] = Field(default_factory=dict, max_length=40)


class DataTable(Body):
    key: str = Field(pattern=IDENTIFIER)
    columns: list[str] = Field(min_length=1, max_length=40)
    units: dict[str, str] = Field(default_factory=dict, max_length=40)
    period: str | None = Field(default=None, max_length=120)
    rows: list[TableRow] = Field(max_length=2000)

    @model_validator(mode="after")
    def row_shape(self):
        if (len(set(self.columns)) != len(self.columns) or not set(self.units) <= set(self.columns)
                or any(len(row.values) != len(self.columns) or not set(row.column_claims) <= set(self.columns)
                       for row in self.rows)):
            raise ValueError("invalid table shape")
        return self


class Chart(Body):
    key: str = Field(pattern=IDENTIFIER)
    title: str = Field(min_length=1, max_length=150)
    table: str = Field(pattern=IDENTIFIER)
    x: str
    y: str


class Disclosure(Body):
    ai_assisted: Literal[True] = True
    data_cutoff: str | None = Field(default=None, max_length=120)
    applicability_scope: str = Field(default="供本次研究目标参考", min_length=1, max_length=600)
    research_specific_limits: list[str] = Field(default_factory=list, max_length=24)


class ResultBody(Body):
    schema_version: Literal[1] = 1
    constraint_revision: int | None = Field(default=None, ge=0)
    constraint_hash: str | None = Field(default=None, max_length=100)
    constraint_subjects: list[str] = Field(default_factory=list, max_length=2000)
    constraint_bindings: list[Binding] = Field(default_factory=list, max_length=4000)
    summary: str = Field(min_length=1, max_length=16000)
    kind: Literal["answer", "analysis", "model", "report"] = "answer"
    sections: list[Section] = Field(default_factory=list, max_length=40)
    claims: list[Claim] = Field(default_factory=list, max_length=150)
    tables: list[DataTable] = Field(default_factory=list, max_length=20)
    charts: list[Chart] = Field(default_factory=list, max_length=20)
    assumptions: list[str] = Field(default_factory=list, max_length=24)
    limitations: list[str] = Field(default_factory=list, max_length=24)
    disclosures: Disclosure = Field(default_factory=Disclosure)

    @property
    def refs(self):
        return sorted({ref for claim in self.claims for ref in claim.evidence}
                      | {ref for table in self.tables for row in table.rows for ref in row.evidence}
                      | {binding.evidence_ref for binding in self.constraint_bindings})

    @property
    def needs_review(self):
        return self.kind != "answer" or any(c.kind == "analysis" for c in self.claims)

    @model_validator(mode="after")
    def unique_keys(self):
        for items in (self.claims, self.tables, self.charts):
            if len({item.key for item in items}) != len(items):
                raise ValueError("duplicate result keys")
        return self


def decimal(value):
    if type(value) not in (str, int, float, Decimal) or len(str(value)) > 100:
        raise ValueError("invalid decimal")
    result = Decimal(str(value))
    if not result.is_finite() or abs(result.adjusted()) > 60:
        raise ValueError("invalid decimal")
    return result


def outcome(key, state, rule, refs, **details):
    return {"key": key, "outcome": state, "rule": rule, "evidence": refs, **details}


def names_other_field(claim, values):
    """A numeric claim may name its selected source field, including in a compound identifier."""
    if claim.value is None:
        return False
    selected = (claim.value_field or "value").casefold()
    wording = claim.text.casefold()
    fields = [key for key in values
              if isinstance(key, str) and key and key.casefold() in wording
              and key not in {"subject", "ticker", "symbol", "code", "period", "date", "as_of",
                              "report_period", "unit", "currency"}]
    if not any(key.casefold() != selected for key in fields):
        return False

    def token(key):
        left = r"(?<![A-Za-z0-9_])" if key[0].isascii() else ""
        right = r"(?![A-Za-z0-9_])" if key[-1].isascii() else ""
        return left + re.escape(key) + right

    pattern = "|".join(token(key) for key in sorted(fields, key=len, reverse=True))
    return any(m.group().casefold() != selected
               for m in re.finditer(pattern, claim.text, flags=re.IGNORECASE))


def financial_inputs(claim, evidence):
    """Resolve each operand independently, including two columns of a single evidence row."""
    if claim.calculation_inputs or claim.calculation_fields:
        raise ValueError("不得混用旧字段映射和有序绑定")
    cells = []
    for binding in claim.calculation_input_bindings:
        source = evidence.get(binding.evidence_ref, {})
        cell = source.get("financial_facts", {}).get(binding.field_id)
        if not cell or cell["missing"] or binding.evidence_ref not in claim.evidence:
            raise ValueError("计算字段缺失、口径冲突或未绑定证据")
        cells.append(cell)
    if not cells:
        raise ValueError("没有计算输入")
    if claim.calculation_rule == "decimal-percent_change.v1":
        if len(cells) != 2 or cells[0]["period"] >= cells[1]["period"]:
            raise ValueError("增长率的输入顺序须为基期、本期")
        for k in ("subject","metric","currency","unit","adjustment","consolidation","accounting_basis","window"):
            if cells[0].get(k) != cells[1].get(k):
                raise ValueError("增长率口径冲突 "+k)
        if "profit" in cells[0]["metric"] or cells[0]["metric"] == "revenue":
            if any(not cells[0].get(k) for k in ("consolidation","accounting_basis","window")):
                raise ValueError("缺少财务报表可比口径")
        if (claim.subject != cells[1]["subject"] or claim.period != cells[1]["period"]
                or claim.unit != "%" or claim.currency is not None):
            raise ValueError("增长率结论主体、本期或百分比单位不符")
    elif claim.calculation_rule != "decimal-divide.v1":
        if any((c["unit"],c["currency"],c["adjustment"]) !=
               (cells[0]["unit"],cells[0]["currency"],cells[0]["adjustment"]) for c in cells):
            raise ValueError("输入单位、币种或复权口径冲突")
        if claim.calculation_rule != "decimal-multiply.v1" and (
                claim.unit != cells[0]["unit"] or claim.currency != cells[0]["currency"]):
            raise ValueError("结果单位或币种不符")
    return cells


def check_claim(claim, evidence, calculations):
    def result(state, rule, **details):
        if state == "passed" and claim.kind != "analysis" and claim.value is not None:
            gaps = display_gaps(claim.text, [claim], {claim.subject} if claim.subject else set(), validating_claim=True, evidence=evidence)
            if gaps:
                return outcome(claim.key, "failed", "claim-display.v2", claim.evidence,
                               reason="结论文字与已核验的数值或单位不一致", locations=gaps[:4])
        return outcome(claim.key, state, rule, claim.evidence, **details)

    if not claim.evidence or not all(locates_content(evidence.get(ref, {}).get("locator")) for ref in claim.evidence):
        return result("unverifiable", "citation.v1", reason="缺少可读取、可定位的依据")
    if any({"needs_ocr","requires_ocr_review"} & set(evidence[ref].get("missing",[])) for ref in claim.evidence):
        return result("unverifiable", "citation.v1", reason="扫描件内容尚待与原页核对")
    if claim.kind == "analysis":
        return result("passed", "citation.v1")
    if claim.kind == "calculation":
        record = calculations.get(claim.calculation) or {}
        if record.get("binding_error"):
            return result("unverifiable", "calculation.v1", reason=record["binding_error"])
        required = {"input_refs", "code_sha256", "environment", "output", "parameters", "output_locator"}
        if (not isinstance(record, dict) or not required <= record.keys() or not isinstance(record.get("rule"), str)
                or record["rule"] not in CALCULATION_RULES):
            return result("unverifiable", "calculation.v1", reason="缺少可核验的版本化计算规则或输入输出关联")
        refs = record["input_refs"]
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in claim.evidence for ref in refs):
            return result("unverifiable", "calculation.v1", reason="计算输入未绑定已核验的证据")
        try:
            values = record["inputs"]
            if not isinstance(values, list) or len(values) != len(refs):
                raise ValueError("input count")
            cells = financial_inputs(claim, evidence) if claim.calculation_input_bindings else []
            if cells and [b.evidence_ref for b in claim.calculation_input_bindings] != refs:
                raise ValueError("input order")
            for index, (ref, value) in enumerate(zip(record["input_refs"], values, strict=True)):
                if cells:
                    observed = cells[index]["value"]
                elif evidence[ref].get("financial_facts"):
                    return result("unverifiable", record["rule"], reason="金融计算须逐项绑定已核验的字段")
                else:
                    observed = evidence[ref]["value"]
                if isinstance(observed, dict):
                    observed = observed.get(claim.calculation_fields.get(ref, "value"))
                if decimal(observed) != decimal(value):
                    return result("failed", record["rule"], reason="计算输入与证据不一致")
            from finance_multiagent.application.finance.arithmetic import evaluate
            inputs = [decimal(value) for value in values]
            if record["rule"] == "pstdev-binary64.v1":
                # Population variance of bounded integers, recomputed in decimal. The measured
                # binary64 rule allows one ULP in the original unit, zero for constant samples.
                import math
                if (not claim.unit or any(evidence[r].get("unit") != claim.unit for r in refs)
                        or not 2 <= len(inputs) <= 30 or any(v != v.to_integral_value() or abs(v)>10**6 for v in inputs)):
                    raise ValueError("outside calibrated range")
                with localcontext() as context:
                    context.prec = 64
                    n = len(inputs)
                    actual = ((n*sum(v*v for v in inputs)-sum(inputs)**2).sqrt())/n
                    tolerance = Decimal.from_float(math.ulp(float(actual))) if actual else Decimal(0)
                    matches = abs(actual-decimal(record["output"])) <= tolerance
                    # Without a requested display precision the stated value must reproduce the stored output.
                    rendered = decimal(record["output"])
            else:
                actual = decimal(evaluate(CALCULATION_RULES[record["rule"]], [str(v) for v in inputs]))
                matches = actual == decimal(record["output"])
                rendered = actual
            if claim.precision is not None:
                with localcontext() as context:
                    context.prec = 160
                    rendered = actual.quantize(Decimal(1).scaleb(-claim.precision), rounding=ROUND_HALF_UP)
            return result("passed" if matches and rendered == decimal(claim.value) else "failed",
                          record["rule"], calculated=str(actual), shown=claim.value, precision=claim.precision)
        except (DecimalException, KeyError, OverflowError, TypeError, ValueError):
            return result("unverifiable", "calculation.v1", reason="无法精确重算")
    usable = [evidence[ref] for ref in claim.evidence if evidence[ref].get("value") is not None]
    if not usable:
        return result("unverifiable", "fact.v1", reason="证据缺少可对照值")
    states = []
    rule = "fact-exact.v1"
    for source in usable:
        observed = source["value"]
        if source.get("financial_facts"):
            from finance_multiagent.application.sources.financial_facts import wording_matches
            cell = source["financial_facts"].get(claim.value_field)
            if not cell or cell["missing"]:
                return result("unverifiable", "iwencai.cell.v1", reason="未绑定有效金融字段或缺少必要口径",
                              missing=cell["missing"] if cell else ["value_field"])
            if not wording_matches(claim.text, cell):
                return result("failed", "iwencai.cell.v1", reason="结论指标或复权口径与来源字段不一致")
            source = cell
            observed = cell["value"]
            rule = cell["mapping_rule"]
        if isinstance(observed, dict):
            if names_other_field(claim, observed):
                return result("failed", "claim-display.v2", reason="结论使用了来源中的其他指标名称")
            observed = observed.get(claim.value_field) if claim.value_field else observed.get("value")
        if observed is None:
            states.append("unverifiable")
            continue
        scope = [(key, getattr(claim, key), source.get(key)) for key in ("subject", "period", "unit", "currency")]
        if any(expected is None and actual is not None for _, expected, actual in scope):
            states.append("unverifiable")
            continue
        if any(expected is not None and actual is None for _, expected, actual in scope):
            states.append("unverifiable")
            continue
        if any(expected != actual for _, expected, actual in scope):
            states.append("failed")
            continue
        try:
            if claim.value is None:
                states.append("passed" if str(observed).strip() == claim.text.strip() else "unverifiable")
                continue
            if claim.precision is not None:
                with localcontext() as context:
                    context.prec = 160
                    observed = decimal(observed).quantize(Decimal(1).scaleb(-claim.precision), rounding=ROUND_HALF_UP)
                rule = "display-half-up.v1"
            states.append("passed" if decimal(observed) == decimal(claim.value) else "failed")
        except (InvalidOperation, OverflowError, TypeError, ValueError):
            states.append("unverifiable")
    state = "passed" if states and set(states) == {"passed"} else "failed" if "failed" in states else "unverifiable"
    return result(state, rule, shown=claim.value, precision=claim.precision)


# Free text can adjoin Latin metric names. Keep the sign, scale and percent marker
# together so that checking only a substring cannot authorize the displayed value.
NUMBER_WIDTH = str.maketrans("０１２３４５６７８９．＋－％", "0123456789.+-%")
DISPLAY_NUMBER = re.compile(r"[+\-−]?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?[%％]?")
DISPLAY_UNIT = re.compile(r"\s*(万亿元|亿元|万元|元/股|元|亿股|万股|股|个百分点|倍|USD|CNY|美元|港元|人民币)")
CLAUSE = re.compile(r"[。；;！!?？\n，]|,(?![0-9]{3}(?:[^0-9]|$))")


def normalized_number(text):
    return text.translate(NUMBER_WIDTH).replace(",", "").replace("−", "-").lstrip("+")


def matches_display(match, clause, fact):
    if fact.value is None:
        return False
    raw = normalized_number(match.group())
    percent = raw.endswith("%")
    if percent and fact.unit not in {"%", "％"}:
        return False
    unit = DISPLAY_UNIT.match(clause, match.end())
    if unit and unit[1] != fact.unit:
        return False
    return normalized_number(fact.value) == raw.removesuffix("%")


def label_pattern(label, *, year=False):
    # Keep quoted ticker codes and periods atomic even when adjacent to Chinese prose.
    prefix = r"(?<![A-Za-z0-9])" if label[0].isascii() else ""
    suffix = r"(?![A-Za-z0-9])" if label[-1].isascii() else ""
    if year and label.isdigit() and len(label) == 4:
        suffix = r"(?=年)"
    return prefix + re.escape(label) + suffix


def display_clauses(text):
    # Keep the currency annotation in the same clause as the number it qualifies.
    text = re.sub(r"(?<=人民币)[，,](?=单位为元[）)])", "", text.translate(NUMBER_WIDTH))
    return CLAUSE.split(text)


def bind_field_dates(clause, facts, evidence):
    """Only a cited provider column in a field reference can supply a compact date."""
    if "[" not in clause or "字段" not in clause or not evidence:
        return clause
    for fact in facts:
        if fact.kind != "fact" or not fact.period or not fact.value_field:
            continue
        for ref in fact.evidence:
            cell = evidence.get(ref, {}).get("financial_facts", {}).get(fact.value_field)
            if not cell or cell.get("missing") or cell.get("period") != fact.period:
                continue
            name = cell.get("original_field")
            if not isinstance(name, str) or not re.fullmatch(r"[^0-9\[\]]{1,120}\[[0-9]{8}\]", name):
                continue
            if name[-9:-1] != fact.period.replace("-", "") or name not in clause:
                continue
            quoted = r'[“"]' + re.escape(name) + r'[”"]'
            pattern = rf"(?:字段(?:名)?(?:为|是|[:：])?\s*{quoted}|{quoted}\s*字段)"
            clause = re.sub(pattern, lambda m: m[0].replace(name, name[:-10]), clause)
    return clause


def metric_caption(clause, fact):
    """Keep the wording around a value so that equal units cannot swap metrics."""
    if fact.subject:
        clause = re.sub(label_pattern(fact.subject), "", clause)
    if fact.period:
        pattern = label_pattern(fact.period, year=True)
        if fact.period.isdigit() and len(fact.period) == 4:
            pattern += "年"
        clause = re.sub(pattern + r"(?:\s*的)?", "", clause)
    for match in DISPLAY_NUMBER.finditer(clause):
        if matches_display(match, clause, fact):
            before = re.sub(r"(?:为|是|[：:])\s*$", "", clause[:match.start()].rstrip())
            after = clause[match.end():].lstrip()
            if fact.unit:
                if fact.unit == "元" and fact.currency == "CNY" and after.startswith("元"):
                    after = re.sub(r"^元(?:（人民币单位为元）|\(人民币单位为元\))", "元", after)
                after = after.removeprefix(fact.unit)
            clause = before + after
            break
    return re.sub(r"\s+", "", clause)


def display_gaps(text, candidates, subjects, *, require_value=False, validating_claim=False, evidence=None):
    """Bind each numeric clause to verified facts in its cited scope."""
    if any(fact.kind == "fact" and fact.value is None and fact.text.strip() == text.strip() for fact in candidates):
        return []
    gaps = []
    for clause in display_clauses(text):
        if not DISPLAY_NUMBER.search(clause):
            continue
        named = {name for name in subjects if re.search(label_pattern(name), clause)}
        scoped = [fact for fact in candidates if not named or fact.subject in named]
        periods = {fact.period for fact in scoped if fact.period and
                   (clause.strip() == fact.period or re.search(label_pattern(fact.period, year=True), clause))}
        if periods:
            scoped = [fact for fact in scoped if fact.period in periods]
        if len(named) > 1 or len(periods) > 1:
            gaps.append(clause[:160])
            continue
        if any(fact.kind == "fact" and fact.value is None and fact.text.strip() == clause.strip() for fact in scoped):
            continue
        clause = bind_field_dates(clause, scoped, evidence)
        original = clause
        for label in named:
            if any(fact.subject == label for fact in scoped):
                clause = re.sub(label_pattern(label), " ", clause)
        for period in periods:
            # An isolated period may label a table row, but a prose metric ending in that year is a value.
            pattern = re.escape(period) if clause.strip() == period else label_pattern(period, year=True)
            clause = re.sub(pattern, " ", clause)
        if require_value and not DISPLAY_NUMBER.search(clause):
            gaps.append(text[:160])
            continue
        if DISPLAY_NUMBER.search(clause) and len({fact.subject for fact in scoped if fact.subject}) > 1 and not named:
            gaps.append(clause[:160])
            continue
        for match in DISPLAY_NUMBER.finditer(clause):
            matched = [fact for fact in scoped if matches_display(match, clause, fact)]
            qualified = []
            for fact in matched:
                caption = metric_caption(original, fact)
                if validating_claim:
                    # Scalar evidence identifies the subject, but cannot authenticate an arbitrary alias.
                    if fact.subject and fact.subject not in named and caption and caption != fact.value_field:
                        continue
                elif caption and caption != fact.value_field and not any(
                    caption == metric_caption(part, fact) for part in display_clauses(fact.text)
                ):
                    continue
                qualified.append(fact)
            if not qualified or len({(fact.subject, fact.period, fact.unit, fact.currency) for fact in qualified}) > 1:
                gaps.append(match.group())
    return gaps


# Dimension headers occur in both human-readable and provider-native tables.
SUBJECT_COLUMNS = {"主体", "研究对象", "标的", "标的名称", "标的代码", "公司", "公司名称", "证券名称",
                   "证券简称", "证券代码", "股票代码", "subject", "company", "ticker", "symbol", "code"}
PERIOD_COLUMNS = {"期间", "报告期", "报告期间", "会计期间", "财报期", "年份", "年度", "日期",
                  "period", "year", "date", "report_period", "as_of"}


def checks(body, evidence, calculations, *, require_fact=False):
    results = [check_claim(claim, evidence, calculations) for claim in body.claims]
    claims = {claim.key: claim for claim in body.claims}
    facts = {claim.key: claim for claim, result in zip(body.claims, results, strict=True)
             if result["outcome"] == "passed" and claim.kind in {"fact", "calculation"}}
    subjects = {claim.subject for claim in facts.values() if claim.subject}
    gaps = []

    def inspect(location, text, candidates):
        missing = display_gaps(text, candidates, subjects, evidence=evidence)
        if missing:
            gaps.append(f"{location}: {', '.join(missing[:4])}")

    def linked(keys):
        selected = set(keys)
        for key in keys:
            if key in claims and claims[key].kind == "analysis":
                selected.update(claims[key].dependencies)
        return [facts[key] for key in selected if key in facts]

    inspect("summary", body.summary, facts.values())
    for claim in body.claims:
        candidates = linked([claim.key])
        for line in [claim.text, *claim.assumptions]:
            inspect(claim.key, line, candidates)
    for section in body.sections:
        gaps.extend(sorted(set(section.claim_keys) - claims.keys()))
        for line in (section.title, section.text):
            inspect(section.title, line, linked(section.claim_keys))
    for line in [*body.assumptions, *body.limitations, body.disclosures.applicability_scope,
                 *body.disclosures.research_specific_limits]:
        inspect("disclosures", line, facts.values())
    for table in body.tables:
        cited = {key for row in table.rows for key in (*row.claim_keys, *row.column_claims.values())}
        for column in table.columns:
            inspect(table.key, column, linked(cited))
    for chart in body.charts:
        table = next((table for table in body.tables if table.key == chart.table), None)
        cited = {key for row in table.rows for key in (*row.claim_keys, *row.column_claims.values())} if table else set()
        inspect(chart.key, chart.title, linked(cited))
    if gaps or (require_fact and not facts):
        results.append(outcome("unbound_facts", "unverifiable", "coverage.v2", [], reason="正文含未绑定的数值或缺少必要事实",
                               locations=gaps[:30]))
    if body.kind == "report" and (not body.sections or not body.claims):
        results.append(outcome("report_content", "unverifiable", "coverage.v1", [], reason="缺少报告正文或证据结论"))
    # Wide financial rows do not have one row-level date. Only a verified, cited cell
    # can support a cutoff, never an unrelated column or the HTTP response time.
    cutoff = body.disclosures.data_cutoff
    bound_period = cutoff and any(
        cell["period"] == cutoff for claim in facts.values() for ref in claim.evidence
        if claim.kind == "fact" and claim.value_field
        if (cell := evidence.get(ref, {}).get("financial_facts", {}).get(claim.value_field)))
    if cutoff and not bound_period and not any(
            str(source.get(key) or "").startswith(body.disclosures.data_cutoff)
            for source in evidence.values() for key in ("as_of", "period")):
        results.append(outcome("data_cutoff", "unverifiable", "disclosure.v1", body.refs, reason="数据截止时点缺少来源支持"))
    tables = {table.key: table for table in body.tables}
    for table in tables.values():
        for index, row in enumerate(table.rows, start=1):
            cell_refs = set(row.claim_keys) | set(row.column_claims.values())
            invalid = (not row.evidence or not cell_refs <= claims.keys()
                       or any(not locates_content(evidence.get(ref, {}).get("locator")) for ref in row.evidence))
            dimensions = {value for column, value in zip(table.columns, row.values, strict=True)
                          if column not in table.units and column not in row.column_claims}
            row_subjects = subjects.intersection(dimensions)
            row_periods = {fact.period for fact in facts.values() if fact.period in dimensions}
            declared = []
            for column, value in zip(table.columns, row.values, strict=True):
                header = column.strip().casefold()
                if header in SUBJECT_COLUMNS or header in PERIOD_COLUMNS:
                    axis = "subject" if header in SUBJECT_COLUMNS else "period"
                    declared.append((axis, value.strip()))
            # Check a declared dimension even if its displayed value has never occurred in any fact.
            if declared:
                row_facts = linked(cell_refs)
                if row_facts:
                    invalid |= not any(all(getattr(fact, axis) == value for axis, value in declared)
                                       for fact in row_facts)
                else:
                    invalid |= not any(all(evidence.get(ref, {}).get(axis) == value for axis, value in declared)
                                       for ref in row.evidence)
            for column, value in zip(table.columns, row.values, strict=True):
                if not DISPLAY_NUMBER.search(value.translate(NUMBER_WIDTH)):
                    continue
                keys = [row.column_claims[column]] if column in row.column_claims else cell_refs
                matching = [fact for fact in linked(keys) if set(fact.evidence) <= set(row.evidence)
                            and all(getattr(fact, axis) == expected for axis, expected in declared)
                            and (not row_subjects or fact.subject in row_subjects)
                            and (not row_periods or fact.period in row_periods)
                            and (column not in table.units or fact.unit == table.units[column])
                            and (table.period is None or fact.period == table.period)]
                invalid |= not matching or bool(display_gaps(
                    value, matching, subjects, require_value=column in table.units or column in row.column_claims))
            if invalid:
                results.append(outcome(f"{table.key}:{index}", "unverifiable", "table.v1", row.evidence,
                                       reason="表格行或数值无法关联同版证据"))
    for chart in body.charts:
        table = tables.get(chart.table)
        if not table or chart.x not in table.columns or chart.y not in table.columns:
            results.append(outcome(chart.key, "failed", "chart.v1", [], reason="图表未绑定当前数据表"))
            continue
        index = table.columns.index(chart.y)
        if not table.rows or any(not NUMBER.fullmatch(row.values[index]) for row in table.rows):
            results.append(outcome(chart.key, "failed", "chart.v1", [], reason="图表数值列含无法核验的单元格"))
    for claim in body.claims:
        if set(claim.dependencies) - claims.keys() or (claim.critical and not claim.critical_reason):
            results.append(outcome(claim.key, "unverifiable", "dependency.v1", claim.evidence,
                                   reason="关键结论缺少可核验的依赖或标记理由"))
    return results or [outcome("evidence", "not_applicable", "coverage.v1", [], reason="概念性回答未声明数值或证据事实")]


def delivery_state(*, ready, review, confirmation, required, formats):
    if ready and review == "passed" and confirmation and all(formats.get(f) == "succeeded" for f in required):
        return "complete"
    return "incomplete"


def review_impact(before, after):
    """Reuse only proven presentation edits; unknown semantic changes expand review."""
    if before is None:
        return {"scope": "full", "claim_keys": [], "sections": []}
    old_claims = {claim.key: claim for claim in before.claims}
    new_claims = {claim.key: claim for claim in after.claims}
    changed = {key for key in old_claims.keys() | new_claims.keys() if old_claims.get(key) != new_claims.get(key)}
    while True:
        downstream = {key for key, claim in new_claims.items() if changed.intersection(claim.dependencies)}
        if downstream <= changed:
            break
        changed |= downstream
    full = (before.kind != after.kind or before.assumptions != after.assumptions
            or before.limitations != after.limitations or before.disclosures != after.disclosures
            or any(claim.kind == "analysis" or claim.critical for key in changed
                   for claim in (old_claims.get(key), new_claims.get(key)) if claim))
    previous = {item.title: item for item in before.sections}
    following = {item.title: item for item in after.sections}
    sections = {name for name in previous.keys() | following.keys()
                if previous.get(name) != following.get(name)
                or (name in following and changed.intersection(following[name].claim_keys))}
    def presentation(body):
        value = body.model_dump(mode="json")
        value["summary"] = " ".join(value["summary"].split())
        for section in value["sections"]:
            section["text"] = " ".join(section["text"].split())
        return value
    if presentation(before) == presentation(after):
        scope = "presentation"
    elif full or not changed or before.tables != after.tables or before.charts != after.charts:
        scope = "full"
    else:
        scope = "targeted"
    return {"scope": scope, "claim_keys": sorted(changed), "sections": sorted(sections)}
