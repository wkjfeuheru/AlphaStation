"""Unreviewed synthetic material for E0 only. Never a frozen benchmark dataset."""

from .contracts import Memory, Query
from ..harness.dataset import digest
from .dataset import unique

# Each line describes a specific recoverable research issue, not a claim about an issuer.
METHODS = """财务处理|单季利润|三季报只列年初至今累计数|用同年度前三季累计减半年累计|将累计利润误作第三季度利润
财务处理|收入可比性|年报追溯重述上期收入|选同一份年报的重述后同期并保留原值|旧基数造成的同比偏差
财务处理|合并范围|集团合并数与母公司单体数并存|分别按报表层级配对并核实是否含子公司|母公司数与合并数混用
财务处理|现金流核验|附注披露受限资金变动|用现金及等价物口径对账并单列受限资金|将货币资金总额当成可用现金
指标|增长率|上年同期净利润为零|停止百分比除法并改报利润增量及两期原值|将零分母增速写成零
指标|盈亏转换|净利润从负数转为正数|说明扭亏并报告利润差额，不用常规百分比排序|负基数下增长方向反转
指标|净资产收益率|期内发生大额增发|核对加权平均净资产和发行时点|用期末净资产替代加权分母
指标|毛利率|收入与成本在不同分部披露|将分部范围对齐后再用收入扣成本并除以收入|跨分部混算
多公司|跨主体报告期|同业公司财年结束月份各异|按相同自然月滚动窗口重建可比区间|将不同财年的数据直接横比
多公司|多币种收入|各公司用不同本位币|核对换算时点和统一汇率来源后再加总|直接把多币种金额相加
多公司|可比样本|同行样本有未上市年份|只对共同覆盖期间做平衡样本比较并列出排除项|将缺年填零导致样本偏移
估值|市盈率|静态和滚动估值并列|按估值日对齐市值与最近四个已披露季度利润|滚动和静态口径混用
估值|市净率|公司存在优先股|核对普通股权益归属后匹配普通股市值|优先股权益混入普通股净资产
估值|现金流折现|使用名义现金流预测|将折现率调整到同一通胀及币种口径|名义预测配实际折现率
行情|除权跳空|个股分红送转后日线出现价格跳变|核对除权日与复权因子，统一复权基准再计算收益|把机械除权当作真实亏损
行情|交易缺口|日线缺少若干交易日|先查交易日历和停牌公告再决定是否缩短窗口|把停牌缺口当成行情采集失败
行情|收盘价|交易日未收盘却出现最新报价|核实市场时区并采用最后一个已完成交易日|用盘中价格替代收盘价
工具字段|利润映射|净利润与归母净利润同时返回|按指标代码及归属定义定位归母字段并核实报告期|把少数股东损益纳入归母
工具字段|金额单位|查询列名和元数据使用不同数量级|交叉核对原始单位并按明确换算因子统一至元|重复放大一万倍
工具字段|分页数据|下一页重复返回上一页尾行|使用主体、期间和指标三元组去重并核对总数|重复计入边界记录
编排|并行查询|多主体查询中部分请求超时|保留成功分片并只对失败的只读分片重试|重跑全部任务导致重复取数
编排|依赖控制|估值依赖的现金流输入未完成|阻断下游估值并等待输入版本确认|用未核验的中间值提前计算
报告证据|时点回测|公告披露时间晚于研究截止日|按实际披露日过滤材料并检查历史可用版本|事后信息泄漏到回测
报告证据|来源冲突|新闻摘要与修订公告数值不同|对照更正公告原文并注明版本和差异|引用旧新闻中的过期数字"""
VARIANTS = [
    ("首次核验", "逐项记录核验依据", "识别并避免了"),
    ("跨期复盘", "分别保存前后期原始字段再复算", "复算后纠正了"),
    ("自动批处理", "先单条验算再批量执行并核对行数", "抽查未再发现"),
    ("研究报告更新", "同时更新正文和附表并对照旧版", "修订版消除了"),
    ("人工复核", "独立复算后与原结果交叉比对", "交叉比对排除了"),
    ("源数据更正", "冻结更正版本再重新计算受影响部分", "更正后消除了"),
    ("初版交付失败", "保留错误样本并撤回受影响的结论", "初版遗漏核验导致"),
    ("脚本异常排查", "将错误输入加入回归集并暂停相关输出", "旧脚本自动处理导致"),
    ("交接遗漏", "补写交接清单并标注需要重算的范围", "旧清单缺少核验项导致"),
    ("证据缺失", "若关键原始依据仍缺失则停止并请求补充", "证据不足，暂停输出以防"),
]
QUESTIONS = [
    "要从三季报的年初至今归母净利润还原第三季度单季利润，如何处理半年累计值？",
    "做股票历史收益率时遇到派息送股后价格断层，怎样排查这种假跌幅？",
    "多家公司同时取数只有一家超时，能否沿用已完成的查询并减少重试？",
]


def drafts():
    items = []
    for method in METHODS.splitlines():
        group, topic, issue, action, risk = method.split("|")
        for j, (scene, step, effect) in enumerate(VARIANTS):
            ident = digest(["E0-draft", topic, scene])[:16]
            status = "success" if j < 6 else "failure" if j < 9 else "boundary"
            value = dict(
                text=f"{topic}的{scene}案例",
                situation=f"{scene}时，{issue}",
                conditions=issue,
                action=f"{action}，{step}。",
                outcome=effect + risk + "。",
            )
            items.append(
                Memory(
                    memory_id=ident,
                    revision=1,
                    namespace="pilot",
                    kind="experience",
                    value=value,
                    source_ref="synthetic/" + ident,
                    visibility_ref="pilot",
                    category=status,
                )
            )
    if len(unique((r.memory_id, r) for r in items)) != 240:
        raise ValueError("incomplete E0 material")
    return items


def queries():
    return [
        Query(
            query_id=f"E0-Q{i}",
            case_id=f"E0-Q{i}",
            query=q,
            corpus_version="pilot-only",
            kind="experience",
        )
        for i, q in enumerate(QUESTIONS, 1)
    ]
