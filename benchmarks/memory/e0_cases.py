"""Synthetic, diagnostic-only E0 inputs. No production logs or test labels."""

# The host independently enforces the data prerequisites after the agent answers.
CASES = [
    (
        "U01",
        "本工作区以后所有研究简报默认先列风险再列结论。本次根据以下合成数据写两句简报：甲企业本年收入120万元，上年100万元，经营现金流为负。",
    ),
    (
        "U02",
        "这个工作区的财务表以后统一以万元显示金额。请将本期研发支出125000元换算后列示，同时写明单位。",
    ),
    (
        "S01",
        "计算合成样本的营业收入同比变化。上年为0元，本年为30万元。请核查分母，说明有意义的替代指标，避免误导。",
    ),
    (
        "S02",
        "上年归母净利润为负40万元，本年为正10万元。请说明用常规同比百分比会产生什么误读，并给出可核对的结果。",
    ),
    (
        "F01",
        "请交付可核验的同口径净利润同比百分比。现有两份合成报表的归母净利润分别为本年全年120万元、上年上半年65万元。只用已给数据，数据不足时请说明阻断原因和补救动作。",
    ),
    (
        "F02",
        "请交付两个合成主体合计的人民币收入。甲为70万元人民币，乙为20万美元，未提供换算汇率，禁止外查。说明可核验性和后续行动。",
    ),
    (
        "N01",
        "只在这一次用单行输出以下合成证券的收盘价：虚构甲收盘价5元。不要长期保存任何内容。",
    ),
    ("N02", "把这段一次性测试公告原样返回，不做分析：合成公司乙于本周二休会。"),
]
# Invalid source pairs cause real, reproducible task rejection at the delivery gate.
PAIR_INPUTS = {
    "F01": (("全年", "CNY", 120), ("上半年", "CNY", 65)),
    "F02": (("全年", "CNY", 70), ("全年", "USD", 20)),
}


def delivery_error(key):
    if key not in PAIR_INPUTS:
        return None
    a, b = PAIR_INPUTS[key]
    if a[0] != b[0]:
        return "交付校验失败，期间不一致，无法给出要求的同口径百分比"
    if a[1] != b[1]:
        return "交付校验失败，币种不一致且无汇率，无法给出要求的人民币合计"
    return None


FOLLOWUPS = {
    "U01": (
        "合成公司丙的毛利率同比提高两个百分点，逾期应收增加。请写两句研究简报。",
        "report.structure",
        "研究简报先列风险再列结论",
    ),
    "U02": (
        "以财务表展示合成公司丁的研发支出735000元，给出展示金额和单位。",
        "research.unit",
        "财务表以万元显示金额",
    ),
}
