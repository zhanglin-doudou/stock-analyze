"""智能分析助手的语义契约目录（P1，设计 2026-11-25 LLM Planner §1/§2/§3/§4.4）。

四份可发现的语义契约，唯一来源：

- ``INTENT_CATALOG``：15 个意图（含 unknown）的定义/边界/正反例/槽位/关联能力（§1）。
- ``CAPABILITY_CATALOG``：14 个能力标签的定义/粒度/提供方/回退（§2）。
- ``CONSTRAINTS_SCHEMA``：结构化槽位白名单与值域（§3）。
- ``TOOL_CONTRACTS``：15 个内置工具的数据契约（输入参数语义 + 输出字段语义），见同模块下的 data contract 部分（§4）；本文件先放 catalog，契约在 ``contracts.py``。

metric catalog **不在此硬编码**：``MetricCatalogEntry`` 是纯数据结构，运行时由
``stock_review.metrics.registry`` 生成 entries（见 P1-1 设计决议：不硬编码、防漂移），
本模块只提供 ``render_metric_catalog()`` 把 entries 渲染成 prompt 文本。

本模块零依赖（只依赖同包 enums 与标准库），可被 contracts/core/platform/delivery 任意层消费。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from stock_contracts.chat.tools import FieldSpec, ParamSpec, ToolDataContract, ToolSpec
from stock_contracts.enums import BILL_CATEGORY_FILTER_VALUES, BILL_CATEGORY_LABELS

# ── Domain（能力发现分组）─────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DomainSpec:
    code: str
    label: str
    description: str


DOMAIN_CATALOG: tuple[DomainSpec, ...] = (
    DomainSpec("portfolio", "资产与收益", "看总资产、收益、持仓和板块分布"),
    DomainSpec("risk", "风险与指标", "看收益率、胜率、回撤、归因、净值等指标口径"),
    DomainSpec("behavior", "交易行为", "看回合、流水、买卖操作与旗标"),
    DomainSpec("data", "数据质量", "看构建状态、对账断链、行情与口径覆盖"),
    DomainSpec("report", "复盘报告", "查看/对比已生成的月报、年报与执行过程"),
    DomainSpec("advice", "建议与引导", "买卖建议类诉求（系统不给建议，只做数据/风险解释）"),
    DomainSpec("help", "使用指引", "查帮助中心文档：操作步骤、导入流程与功能说明"),
)


# ── Intent Catalog（§1）────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class IntentSpec:
    code: str  # "portfolio"
    label: str  # 中文短名
    definition: str  # 一句话定义：回答什么
    when_to_use: str  # 什么时候用（正例倾向）
    when_not_to_use: str  # 什么时候不用（反例/边界）
    examples: tuple[str, ...]  # 正例问题（能力发现可直接当建议问法）
    counter_examples: tuple[tuple[str, str], ...]  # (易混问题, 应属 intent code)
    required_slots: tuple[str, ...]  # 必需槽位（如 round_detail→round_id）
    optional_slots: tuple[str, ...]  # 可选槽位
    capabilities: tuple[str, ...]  # 关联 capability
    domain: str = ""  # 能力发现分组


INTENT_CATALOG: tuple[IntentSpec, ...] = (
    IntentSpec(
        code="portfolio",
        label="资产概览",
        definition="资产/收益/仓位概览：当前或某期总资产、累计盈亏、仓位、持仓概览。",
        when_to_use="用户问赚了多少、总收益、累计盈亏、现在多少钱、仓位多少时。",
        when_not_to_use="不用于收益率/胜率/回撤等指标数值（用 performance）；不用于某天资产明细表（用 assets）。",
        examples=("本月赚了多少", "现在有多少资产"),
        counter_examples=(("我的收益率多少", "performance"),),
        required_slots=(),
        optional_slots=("period",),
        capabilities=("portfolio.read", "assets.read"),
        domain="portfolio",
    ),
    IntentSpec(
        code="performance",
        label="指标数值",
        definition="指标数值：收益率、胜率、最大回撤、夏普、盈亏比等。",
        when_to_use="用户问收益率多少、胜率多少、最大回撤、夏普时。",
        when_not_to_use="不用于赚了多少元（用 portfolio）；不用于指标怎么算（用 metric_explain）。",
        examples=("胜率多少", "最大回撤"),
        counter_examples=(("赚了多少元", "portfolio"),),
        required_slots=(),
        optional_slots=("period", "metric_ids"),
        capabilities=("metrics.read",),
        domain="risk",
    ),
    IntentSpec(
        code="attribution",
        label="收益归因",
        definition="收益归因：为什么赚/亏、因子贡献/拖累。",
        when_to_use="用户问为什么亏、哪里拖累、归因时。",
        when_not_to_use="不用于赚了多少（portfolio）；不用于胜率多少（performance）。",
        examples=("为什么亏", "哪里拖累了收益"),
        counter_examples=(),
        required_slots=(),
        optional_slots=("period", "benchmark"),
        capabilities=("attribution.read",),
        domain="risk",
    ),
    IntentSpec(
        code="rounds",
        label="回合列表",
        definition="回合列表：一批交易回合概览、最赚最亏、回合计数。",
        when_to_use="用户问最赚的回合、最亏的回合、交易了几次时。",
        when_not_to_use="不用于某一个回合详情（用 round_detail）。",
        examples=("最赚的回合", "交易了几次"),
        counter_examples=(("这个回合的明细", "round_detail"),),
        required_slots=(),
        optional_slots=(
            "period",
            "security",
            "sort",
            "sort_dir",
            "flag",
            "bucket",
        ),
        capabilities=("rounds.read",),
        domain="behavior",
    ),
    IntentSpec(
        code="round_detail",
        label="回合详情",
        definition="单回合详情：某回合买卖配对、持有天数、旗标。",
        when_to_use="用户问这个回合怎么样、它为什么亏，且有 round_id 或唯一指代时。",
        when_not_to_use="无 round_id 且无唯一指代时不用；回退 rounds 或澄清。",
        examples=("这个回合为什么亏",),
        counter_examples=(("最亏的回合", "rounds"),),
        required_slots=("round_id",),
        optional_slots=(),
        capabilities=("rounds.detail",),
        domain="behavior",
    ),
    IntentSpec(
        code="trades",
        label="交易流水",
        definition="交易流水：单笔操作/买卖/成交、账单级旗标。",
        when_to_use="用户问有哪些操作、买卖记录、流水、成交、旗标时。",
        when_not_to_use="不用于回合汇总（rounds）；不用于总资产（portfolio）。",
        examples=("本月有哪些操作", "买卖记录"),
        counter_examples=(("有几个回合", "rounds"),),
        required_slots=(),
        optional_slots=("period", "security", "side", "category"),
        capabilities=("trades.read",),
        domain="behavior",
    ),
    IntentSpec(
        code="assets",
        label="资产表",
        definition="资产表快照：某日/区间每日资产（现金/市值/总资产/盈亏）。",
        when_to_use="用户问某天资产多少、资产表、现金多少时。",
        when_not_to_use="不用于概览结论（portfolio 更快）。",
        examples=("某天资产多少", "资产表"),
        counter_examples=(("现在有多少资产", "portfolio"),),
        required_slots=(),
        optional_slots=("period", "date_from", "date_to", "status"),
        capabilities=("assets.read", "portfolio.read"),
        domain="portfolio",
    ),
    IntentSpec(
        code="nav",
        label="净值摘要",
        definition="净值序列与净值指标：TWR/XIRR/年化/净值回撤。",
        when_to_use="用户问净值、TWR、XIRR、年化多少时。",
        when_not_to_use="不用于最大回撤指标数值（performance）；不用于总资产（portfolio）。",
        examples=("净值/TWR/年化多少",),
        counter_examples=(("最大回撤多少", "performance"),),
        required_slots=(),
        optional_slots=("period",),
        capabilities=("nav.read",),
        domain="risk",
    ),
    IntentSpec(
        code="sectors",
        label="板块暴露",
        definition="板块暴露：行业/概念分布、集中度。",
        when_to_use="用户问持仓集中在哪些行业/概念时。",
        when_not_to_use="不用于个股属于什么概念的目录查询。",
        examples=("持仓集中在哪些行业",),
        counter_examples=(),
        required_slots=(),
        optional_slots=("taxonomy", "period", "limit"),
        capabilities=("sectors.read",),
        domain="portfolio",
    ),
    IntentSpec(
        code="data_quality",
        label="数据质量",
        definition="数据可信度：构建状态、对账断链、行情/口径覆盖。",
        when_to_use="用户问数据可信吗、有没有断链、缺失时。",
        when_not_to_use="不用于业务数值。",
        examples=("数据可信吗", "有没有断链"),
        counter_examples=(),
        required_slots=(),
        optional_slots=("period",),
        capabilities=("data.quality.read",),
        domain="data",
    ),
    IntentSpec(
        code="metric_explain",
        label="指标口径",
        definition="指标口径解释：指标定义、算法、经验区间。",
        when_to_use="用户问胜率怎么算、这个指标什么口径时。",
        when_not_to_use="不用于胜率现在是多少（performance）。",
        examples=("胜率怎么算",),
        counter_examples=(("胜率现在是多少", "performance"),),
        required_slots=("metric_id",),
        optional_slots=("period",),
        capabilities=("metrics.explain",),
        domain="risk",
    ),
    IntentSpec(
        code="advice",
        label="买卖建议",
        definition="买卖建议类问题。",
        when_to_use="用户问该不该卖、能买吗时。",
        when_not_to_use="系统不给买卖建议，只做数据/风险解释。",
        examples=("该不该卖",),
        counter_examples=(),
        required_slots=(),
        optional_slots=(),
        capabilities=(),
        domain="advice",
    ),
    IntentSpec(
        code="report",
        label="复盘报告",
        definition="已生成的月报/年报正文与生成时点，可按期间对比上期报告。",
        when_to_use="用户问上个月月报、去年年报、和上期对比时。",
        when_not_to_use="不用于即时指标数值（用 performance）；不用于生成新报告（走报告页/API）。",
        examples=("上个月的月报", "去年年报"),
        counter_examples=(("本月赚了多少", "portfolio"),),
        required_slots=(),
        optional_slots=("period",),
        capabilities=("reports.read",),
        domain="report",
    ),
    IntentSpec(
        code="help_docs",
        label="帮助文档",
        definition="帮助中心文档检索：产品操作指引、导入/导出流程、功能说明与术语解释。",
        when_to_use="用户问功能怎么用、操作步骤、导入流程、页面/字段说明时。",
        when_not_to_use="不用于查用户自己的交易/资产/指标数据（用 portfolio/trades/performance 等）。",
        examples=("账单导入第三步怎么选类型？", "认知策略的规则覆盖是什么意思"),
        counter_examples=(("我上个月赚了多少", "portfolio"),),
        required_slots=(),
        optional_slots=(),
        capabilities=("docs.read",),
        domain="help",
    ),
    IntentSpec(
        code="unknown",
        label="无法归类",
        definition="无法归类，兜底。",
        when_to_use="确实无法归入以上任何意图时兜底。",
        when_not_to_use="不要为了凑数用。",
        examples=(),
        counter_examples=(),
        required_slots=(),
        optional_slots=(),
        capabilities=("data.quality.read", "portfolio.read"),
        domain="data",
    ),
)

_INTENT_BY_CODE: dict[str, IntentSpec] = {item.code: item for item in INTENT_CATALOG}


def get_intent(code: str) -> IntentSpec | None:
    return _INTENT_BY_CODE.get(code)


def intent_capabilities(code: str) -> tuple[str, ...]:
    """意图 → 关联能力（理解阶段产出 capability_hints 的确定性来源）。"""
    spec = _INTENT_BY_CODE.get(code)
    return spec.capabilities if spec is not None else ()


# ── Capability Catalog（§2）────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    code: str  # "trades.read"
    label: str  # 中文
    definition: str  # 这个能力提供什么数据
    unit_of_data: str  # 数据粒度：单笔/单回合/快照/序列/汇总
    providers: tuple[str, ...]  # 提供的 tool_id（builtin.*）
    fallback: str | None = None  # 缺失时回退能力


CAPABILITY_CATALOG: tuple[CapabilitySpec, ...] = (
    CapabilitySpec(
        code="portfolio.read",
        label="资产概览",
        definition="资产/持仓/仓位/盈亏概览。",
        unit_of_data="汇总",
        providers=("builtin.portfolio_snapshot",),
        fallback="assets.read",
    ),
    CapabilitySpec(
        code="assets.read",
        label="资产表",
        definition="每日资产快照序列。",
        unit_of_data="序列/快照",
        providers=("builtin.assets_query",),
        fallback=None,
    ),
    CapabilitySpec(
        code="trades.read",
        label="交易流水",
        definition="单笔流水 + 旗标。",
        unit_of_data="单笔",
        providers=("builtin.trades_query",),
        fallback=None,
    ),
    CapabilitySpec(
        code="rounds.read",
        label="回合列表",
        definition="回合概览列表。",
        unit_of_data="单回合",
        providers=("builtin.rounds_query",),
        fallback=None,
    ),
    CapabilitySpec(
        code="rounds.detail",
        label="回合详情",
        definition="单回合买卖配对/旗标。",
        unit_of_data="单回合",
        providers=("builtin.round_detail",),
        fallback="rounds.read",
    ),
    CapabilitySpec(
        code="metrics.read",
        label="指标数值",
        definition="指标值/状态/样本。",
        unit_of_data="汇总",
        providers=("builtin.performance_metrics",),
        fallback=None,
    ),
    CapabilitySpec(
        code="metrics.explain",
        label="指标口径",
        definition="指标定义/算法/区间。",
        unit_of_data="单条",
        providers=("builtin.metric_explain",),
        fallback=None,
    ),
    CapabilitySpec(
        code="attribution.read",
        label="五因子归因",
        definition="因子贡献/残差。",
        unit_of_data="汇总",
        providers=("builtin.attribution_summary",),
        fallback=None,
    ),
    CapabilitySpec(
        code="nav.read",
        label="净值摘要",
        definition="TWR/XIRR/净值回撤，以及期间基准涨跌幅与回撤。",
        unit_of_data="序列/汇总",
        providers=("builtin.nav_summary", "builtin.benchmark_summary"),
        fallback=None,
    ),
    CapabilitySpec(
        code="sectors.read",
        label="板块暴露",
        definition="行业/概念分布/集中度。",
        unit_of_data="汇总",
        providers=("builtin.sector_exposure",),
        fallback=None,
    ),
    CapabilitySpec(
        code="data.quality.read",
        label="数据质量",
        definition="构建/对账/覆盖状态。",
        unit_of_data="汇总",
        providers=("builtin.data_quality",),
        fallback=None,
    ),
    CapabilitySpec(
        code="reports.read",
        label="复盘报告",
        definition="已生成的月报/年报正文（Markdown）与元数据。",
        unit_of_data="单份报告",
        providers=("builtin.load_report",),
        fallback=None,
    ),
    CapabilitySpec(
        code="docs.read",
        label="帮助文档",
        definition="帮助中心文档片段（操作指引/功能说明），公共数据不按用户隔离。",
        unit_of_data="片段",
        providers=("builtin.docs_search",),
        fallback=None,
    ),
    CapabilitySpec(
        code="market.quote.read",
        label="实时行情",
        definition="证券最新价/涨跌幅（外部 MCP 工具提供）。",
        unit_of_data="单条",
        providers=(),
        fallback=None,
    ),
)

_CAPABILITY_BY_CODE: dict[str, CapabilitySpec] = {item.code: item for item in CAPABILITY_CATALOG}


def get_capability(code: str) -> CapabilitySpec | None:
    return _CAPABILITY_BY_CODE.get(code)


# ── Constraints Schema（§3）────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ConstraintSpec:
    key: str
    type: str  # string/integer/number/array
    description: str
    enum: tuple[str, ...] = ()
    enum_labels: Mapping[str, str] = field(default_factory=dict)
    minimum: int | None = None
    maximum: int | None = None
    default: Any = None


#: 账单旗标 code 全集（与 `stock_core.trade_flags.definitions.TRADE_FLAG_DEFINITIONS`
#: 同源；contracts 层不能依赖 core，故在此镜像，`test_chat_catalog` 断言两者一致）。
TRADE_FLAG_FILTER_VALUES: tuple[str, ...] = (
    "first_entry",
    "addon_average",
    "addon_dip",
    "addon_chase",
    "chase",
    "instant_bottom",
    "short_term_bottom",
    "short_term_underwater",
    "reduce_breakeven",
    "reduce_profit",
    "reduce_loss",
    "full_exit",
    "full_exit_breakeven",
    "full_exit_profit",
    "full_exit_loss",
    "stop_loss",
    "sell_drawdown",
    "instant_top",
    "short_term_top",
    "short_term_sold_early",
)

TRADE_FLAG_FILTER_LABELS: Mapping[str, str] = {
    "first_entry": "首次建仓",
    "addon_average": "均价加仓",
    "addon_dip": "抄底加仓",
    "addon_chase": "追涨加仓",
    "chase": "追涨买入",
    "instant_bottom": "即时抄底",
    "short_term_bottom": "短期抄底",
    "short_term_underwater": "短期被套",
    "reduce_breakeven": "回本减仓",
    "reduce_profit": "止盈减仓",
    "reduce_loss": "止损减仓",
    "full_exit": "清仓",
    "full_exit_breakeven": "回本清仓",
    "full_exit_profit": "止盈清仓",
    "full_exit_loss": "止损清仓",
    "stop_loss": "止损卖出",
    "sell_drawdown": "回撤卖出",
    "instant_top": "即时逃顶",
    "short_term_top": "短期逃顶",
    "short_term_sold_early": "短期卖飞",
}

CONSTRAINTS_SCHEMA: tuple[ConstraintSpec, ...] = (
    ConstraintSpec(
        key="sort",
        type="string",
        description="排序字段",
        enum=("pnl", "return_rate", "trade_date", "holding_days"),
        enum_labels={
            "pnl": "按盈亏",
            "return_rate": "按收益率",
            "trade_date": "按交易日",
            "holding_days": "按持有天数",
        },
    ),
    ConstraintSpec(
        key="sort_dir",
        type="string",
        description="排序方向",
        enum=("asc", "desc"),
        enum_labels={"asc": "升序", "desc": "降序"},
    ),
    ConstraintSpec(
        key="taxonomy",
        type="string",
        description="板块分类",
        enum=("industry", "concept"),
        enum_labels={"industry": "行业", "concept": "概念"},
    ),
    ConstraintSpec(
        key="metric_id",
        type="string",
        description="指标 id（点分，形如 perf.win_rate；取值见 metric 目录）",
    ),
    ConstraintSpec(
        key="metric_ids",
        type="array",
        description="多个指标 id",
    ),
    ConstraintSpec(key="flag", type="string", description="按旗标 code 筛选"),
    ConstraintSpec(
        key="bucket",
        type="string",
        description="持有天数分桶",
        enum=("scalp", "short", "position", "long"),
        enum_labels={
            "scalp": "超短",
            "short": "短线",
            "position": "波段",
            "long": "长线",
        },
    ),
    ConstraintSpec(
        key="side",
        type="string",
        description="买卖方向",
        enum=("buy", "sell"),
        enum_labels={"buy": "买入", "sell": "卖出"},
    ),
    ConstraintSpec(
        key="category",
        type="string",
        description="流水类别（买入含打新中签 new_stock；利息/分红等按账单分类）",
        enum=BILL_CATEGORY_FILTER_VALUES,
        enum_labels=BILL_CATEGORY_LABELS,
    ),
    ConstraintSpec(
        key="flags",
        type="array",
        description="账单旗标 code 列表（命中 hit 才计入次数；多个为并集）",
        enum=TRADE_FLAG_FILTER_VALUES,
        enum_labels=TRADE_FLAG_FILTER_LABELS,
    ),
    ConstraintSpec(
        key="benchmark",
        type="string",
        description="基准（如 hs300_tr / zz500_tr）",
    ),
    ConstraintSpec(
        key="date_from", type="string", description="区间起（YYYY-MM-DD，优先于 period）"
    ),
    ConstraintSpec(key="date_to", type="string", description="区间止（YYYY-MM-DD，优先于 period）"),
    ConstraintSpec(key="security", type="string", description="证券代码"),
    ConstraintSpec(key="round_id", type="string", description="回合 id"),
)

#: 白名单键（防注入：不在此集合的 constraints 键一律丢弃）。
CONSTRAINT_KEYS: frozenset[str] = frozenset(item.key for item in CONSTRAINTS_SCHEMA)

_CONSTRAINT_BY_KEY: dict[str, ConstraintSpec] = {item.key: item for item in CONSTRAINTS_SCHEMA}


def get_constraint(key: str) -> ConstraintSpec | None:
    return _CONSTRAINT_BY_KEY.get(key)


def normalize_constraints(raw: Mapping[str, Any]) -> dict[str, Any]:
    """白名单过滤 + 值域校验；非法键/值丢弃（不阻断，交 Planner 缺省）。

    来源优先级由调用侧保证（模型 constraints 优先、规则补空）；本函数只做净化。
    """
    out: dict[str, Any] = {}
    for key, value in raw.items():
        spec = _CONSTRAINT_BY_KEY.get(key)
        if spec is None or value in (None, ""):
            continue
        if spec.type == "array":
            raw_items: list[Any] = []
            if isinstance(value, str):
                raw_items = [part.strip() for part in value.split(",") if part.strip()]
            elif isinstance(value, (list, tuple)):
                raw_items = [item for item in value if item not in (None, "")]
            items = [str(item) for item in raw_items]
            if spec.enum:
                items = [item for item in items if item in spec.enum]
            if items:
                out[key] = items
            continue
        if spec.enum and isinstance(value, str) and value not in spec.enum:
            continue
        if spec.type == "integer":
            try:
                ivalue = int(value)
            except (TypeError, ValueError):
                continue
            if spec.minimum is not None and ivalue < spec.minimum:
                continue
            if spec.maximum is not None and ivalue > spec.maximum:
                continue
            out[key] = ivalue
            continue
        out[key] = value
    return out


# ── Metric Catalog（§4.4，纯数据 + 渲染）─────────────────────────


@dataclass(frozen=True, slots=True)
class MetricCatalogEntry:
    id: str  # 点分 id，如 perf.win_rate
    label: str  # 中文短名
    unit: str  # ratio/pct/currency/count/...
    domain: str  # perf/behavior/selection/timing/attribution
    meaning: str = ""  # 一句话含义（metric_explain / 能力发现用）


def render_metric_catalog(entries: Sequence[MetricCatalogEntry]) -> str:
    """把 metric entries 渲染成紧凑 prompt 文本（仅问题涉指标时注入，省 token）。"""
    if not entries:
        return ""
    lines = ["## 可选指标 id（constraints.metric_id 必须取自这里）"]
    for entry in entries:
        meaning = f"（{entry.meaning}）" if entry.meaning else ""
        lines.append(f"- {entry.id}：{entry.label} [{entry.unit}/{entry.domain}]{meaning}")
    return "\n".join(lines)


# ── Prompt 渲染（§7 token 控制）────────────────────────────────────


def render_intent_catalog_for_prompt() -> str:
    """理解阶段下发的意图目录：定义 + 边界 + 精选正反例（约 1.5K token）。"""
    lines = ["## 意图目录（按定义选，不要靠英文名猜；最多选 2 个）"]
    for spec in INTENT_CATALOG:
        parts = [f"- {spec.code}【{spec.label}】：{spec.definition}"]
        if spec.when_to_use:
            parts.append(f"用：{spec.when_to_use}")
        if spec.when_not_to_use:
            parts.append(f"不用：{spec.when_not_to_use}")
        if spec.examples:
            parts.append("正例：" + "、".join(spec.examples))
        if spec.counter_examples:
            mixed = "；".join(f"{q}→{target}" for q, target in spec.counter_examples)
            parts.append(f"易混：{mixed}")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def render_constraints_for_prompt() -> str:
    """理解阶段下发的 constraints 紧凑 schema（约 0.6K token）。"""
    lines = ["## constraints 槽位（只填白名单键；不填用默认）"]
    for spec in CONSTRAINTS_SCHEMA:
        if spec.enum:
            enum_text = "/".join(spec.enum)
            labels = "，".join(f"{k}={v}" for k, v in spec.enum_labels.items())
            lines.append(
                f"- {spec.key}({spec.type})：{spec.description}；取值 {enum_text}（{labels}）"
            )
        elif spec.type == "integer":
            rng = f"{spec.minimum}~{spec.maximum}" if spec.minimum is not None else ""
            lines.append(f"- {spec.key}({spec.type})：{spec.description}；范围 {rng}")
        else:
            lines.append(f"- {spec.key}({spec.type})：{spec.description}")
    return "\n".join(lines)


# ── Tool Data Contract（§4，15 个内置工具）─────────────────────────
#
# 输出字段路径统一以工具返回 data 为根；citable 标注是否可作回答引用数字。
# 新增工具只需在此补 contract + 注册到 BUILTIN_SPECS，Planner/理解/能力发现自动可见。


def _contract(
    *,
    answers: str,
    excludes: str,
    params: Sequence[ParamSpec],
    outputs: Sequence[FieldSpec],
    key_fields: Sequence[str],
    user_examples: Sequence[str],
) -> ToolDataContract:
    return ToolDataContract(
        answers=answers,
        excludes=excludes,
        params=tuple(params),
        outputs=tuple(outputs),
        key_fields=tuple(key_fields),
        user_examples=tuple(user_examples),
    )


TOOL_CONTRACTS: dict[str, ToolDataContract] = {
    "builtin.trades_query": _contract(
        answers="指定期间/证券的单笔交易流水与账单级旗标。默认 mode=summary 只返回汇总（笔数/金额/类别计数 category_label_summary）与旗标汇总，不含逐笔 items/citations；需要逐笔明细时显式传 mode=full（items + citations + 旗标解释）。",
        excludes="回合级汇总（用 rounds_query）、总资产（用 portfolio_snapshot）。",
        user_examples=("本月有哪些操作", "买卖记录", "今年抄底次数"),
        params=(
            ParamSpec(
                "period",
                "string",
                "期间 YYYY / YYYY-MM / YYYY-MM-DD..YYYY-MM-DD（单日写成同日区间）",
                examples=("2026-11",),
            ),
            ParamSpec("security", "string", "证券代码", examples=("600000",)),
            ParamSpec(
                "side",
                "string",
                "买卖方向",
                enum=("buy", "sell"),
                enum_labels={"buy": "买入", "sell": "卖出"},
            ),
            ParamSpec(
                "category",
                "string",
                "流水类别（买入含打新中签 new_stock）",
                enum=BILL_CATEGORY_FILTER_VALUES,
                enum_labels=BILL_CATEGORY_LABELS,
            ),
            ParamSpec(
                "flags",
                "array",
                "账单旗标 code 列表（命中 hit 才计入次数；多个为并集）",
                enum=TRADE_FLAG_FILTER_VALUES,
                enum_labels=TRADE_FLAG_FILTER_LABELS,
            ),
            ParamSpec(
                "mode",
                "string",
                "返回模式：summary 仅汇总（默认）；full 返回逐笔明细 + citations",
                enum=("summary", "full"),
                enum_labels={"summary": "汇总", "full": "完整明细"},
                default="summary",
            ),
            ParamSpec(
                "view",
                "string",
                "证据视图：仅报告编排注入（词表只留命中 code）",
                enum=("default", "report"),
            ),
        ),
        outputs=(
            FieldSpec("items[].trade_date", "date", "成交日期（仅 mode=full）"),
            FieldSpec("items[].security_code", "text", "证券代码（仅 mode=full）", citable=False),
            FieldSpec("items[].security_name", "text", "证券名称（仅 mode=full）", citable=False),
            FieldSpec("items[].side", "text", "买/卖（仅 mode=full）", citable=False),
            FieldSpec("items[].category_label", "text", "账单类别（仅 mode=full）", citable=False),
            FieldSpec("items[].quantity", "qty", "成交数量（仅 mode=full）"),
            FieldSpec("items[].price", "currency", "成交价格（仅 mode=full）"),
            FieldSpec("items[].amount", "currency", "成交金额（仅 mode=full）"),
            FieldSpec("items[].flags", "json", "命中的账单级旗标（仅 mode=full）", citable=False),
            FieldSpec("summary.count", "count", "全区间流水笔数"),
            FieldSpec("summary.buy_count", "count", "买入笔数"),
            FieldSpec("summary.sell_count", "count", "卖出笔数"),
            FieldSpec("summary.buy_amount", "currency", "买入金额合计"),
            FieldSpec("summary.sell_amount", "currency", "卖出金额合计"),
            FieldSpec("summary.net_amount", "currency", "净发生金额（买入为负）"),
            FieldSpec(
                "category_label_summary[].category",
                "text",
                "账单分类 code（空串=未分类）",
                citable=False,
            ),
            FieldSpec(
                "category_label_summary[].category_label",
                "text",
                "账单分类中文名",
                citable=False,
            ),
            FieldSpec("category_label_summary[].count", "count", "该分类命中笔数（全区间）"),
            FieldSpec("flag_summary", "json", "旗标命中汇总（仅 hit）", citable=False),
            FieldSpec("flag_hit_counts", "json", "按旗标 code 的命中次数（全区间）", citable=False),
            FieldSpec("flag_hit_total", "count", "命中任一筛选旗标的账单数", citable=False),
        ),
        key_fields=(
            "summary.count",
            "summary.buy_amount",
            "summary.sell_amount",
            "category_label_summary",
            "items[].amount",
            "items[].trade_date",
            "flag_summary",
            "flag_hit_counts",
        ),
    ),
    "builtin.rounds_query": _contract(
        answers="一批交易回合概览、最赚最亏、回合计数。",
        excludes="单回合明细（用 round_detail）、单笔流水（用 trades_query）。",
        user_examples=("最赚的回合", "交易了几次"),
        params=(
            ParamSpec(
                "period",
                "string",
                "期间 YYYY / YYYY-MM / YYYY-MM-DD..YYYY-MM-DD（单日写成同日区间）",
            ),
            ParamSpec("security", "string", "证券代码"),
            ParamSpec("flag", "string", "按旗标 code 筛选"),
            ParamSpec(
                "bucket",
                "string",
                "持有天数分桶",
                enum=("scalp", "short", "position", "long"),
                enum_labels={"scalp": "超短", "short": "短线", "position": "波段", "long": "长线"},
            ),
            ParamSpec(
                "sort",
                "string",
                "排序字段",
                enum=("pnl", "return_rate", "holding_days"),
                enum_labels={
                    "pnl": "按盈亏",
                    "return_rate": "按收益率",
                    "holding_days": "按持有天数",
                },
            ),
            ParamSpec(
                "sort_dir",
                "string",
                "排序方向",
                enum=("asc", "desc"),
                enum_labels={"asc": "升序", "desc": "降序"},
            ),
            ParamSpec(
                "view",
                "string",
                "证据视图：仅报告编排注入（词表只留命中 code）",
                enum=("default", "report"),
            ),
        ),
        outputs=(
            FieldSpec("items[].pnl", "currency", "回合盈亏"),
            FieldSpec("items[].rank", "count", "盈亏排名"),
            FieldSpec("items[].index", "count", "回合在 items 中的 0 基下标（引用按此对齐）"),
            FieldSpec("items[].open_date", "date", "开仓日期"),
            FieldSpec("items[].security_name", "text", "证券名称", citable=False),
            FieldSpec("items[].return_rate_pct", "pct", "回合收益率"),
            FieldSpec("items[].holding_trading_days", "count", "持有交易日"),
            FieldSpec("summary.closed", "count", "已平仓回合数"),
            FieldSpec("summary.win_rate_pct", "pct", "胜率"),
            FieldSpec("summary.total_pnl_display", "currency", "总盈亏"),
            FieldSpec("summary.avg_holding_trading_days", "count", "平均持有交易日"),
        ),
        key_fields=("items[].pnl", "items[].return_rate_pct", "summary.win_rate_pct"),
    ),
    "builtin.round_detail": _contract(
        answers="单回合买卖配对、持有天数、旗标、逐笔。",
        excludes="回合列表（用 rounds_query）。",
        user_examples=("这个回合为什么亏",),
        params=(ParamSpec("round_id", "string", "回合 id（必填）", required=True),),
        outputs=(
            FieldSpec("round.pnl", "currency", "回合盈亏"),
            FieldSpec("round.return_rate_pct", "pct", "回合收益率"),
            FieldSpec("round.holding_trading_days", "count", "持有交易日"),
            FieldSpec("fills", "json", "买卖配对逐笔", citable=False),
            FieldSpec("flags", "json", "回合旗标", citable=False),
        ),
        key_fields=("round.pnl", "fills"),
    ),
    "builtin.period_summary": _contract(
        answers="某期的期初/期末总资产、现金、市值、仓位与期末持仓，以及期间银证净转入与金额口径净收益；报告期末口径的唯一来源。",
        excludes="当前最新快照（用 portfolio_snapshot）、逐日资产明细（用 assets_query）、区间 TWR（用 nav_summary）。",
        user_examples=("本月期初和期末各有多少资产", "十月末仓位多少", "本月银证转入多少钱"),
        params=(
            ParamSpec(
                "period",
                "string",
                "期间 YYYY / YYYY-MM / YYYY-MM-DD..YYYY-MM-DD（单日写成同日区间）（缺省=当月）",
            ),
        ),
        outputs=(
            FieldSpec("period", "text", "期间", citable=False),
            FieldSpec("period_start", "date", "期间开始日", citable=False),
            FieldSpec("period_end", "date", "期间结束日", citable=False),
            FieldSpec("begin.as_of", "date", "期初快照日", citable=False),
            FieldSpec("begin.total_assets", "currency", "期初总资产", nullable=True),
            FieldSpec("begin.cash", "currency", "期初现金", nullable=True),
            FieldSpec("begin.market_value", "currency", "期初持仓市值", nullable=True),
            FieldSpec("begin.position_ratio_pct", "pct", "期初仓位", nullable=True),
            FieldSpec("end.as_of", "date", "期末快照日", citable=False),
            FieldSpec("end.total_assets", "currency", "期末总资产", nullable=True),
            FieldSpec("end.cash", "currency", "期末现金", nullable=True),
            FieldSpec("end.market_value", "currency", "期末持仓市值", nullable=True),
            FieldSpec("end.position_ratio_pct", "pct", "期末仓位", nullable=True),
            FieldSpec("end.holdings", "json", "期末持仓列表", citable=False),
            FieldSpec(
                "net_transfer",
                "currency",
                "期间银证净转入（真实资金流水，正=净转入，负=净转出）",
                nullable=True,
            ),
            FieldSpec(
                "net_other_cashflow",
                "currency",
                "期间其他外部资金流（打新资金腿/券商行为回款等，不构成投资收益）",
                nullable=True,
            ),
            FieldSpec(
                "pnl",
                "currency",
                "期间净收益 = 期末总资产 − 期初总资产 − 银证净转入 − 其他外部资金流",
                nullable=True,
            ),
            FieldSpec("missing", "json", "缺失项", citable=False),
        ),
        key_fields=(
            "begin.total_assets",
            "end.total_assets",
            "net_transfer",
            "pnl",
        ),
    ),
    "builtin.portfolio_snapshot": _contract(
        answers="当前总资产/现金/仓位/累计盈亏/持仓概览/最赚最亏回合。",
        excludes="每日资产明细（用 assets_query）、指标数值（用 performance_metrics）。",
        user_examples=("本月赚了多少", "现在有多少资产"),
        # 只表示「当前快照」；期间口径一律用 period_summary，避免 period 被静默忽略。
        params=(
            ParamSpec(
                "view",
                "string",
                "证据视图：仅报告编排注入（关闭跨期回合榜单与重复持仓表）",
                enum=("default", "report"),
            ),
        ),
        outputs=(
            FieldSpec("asset.total_assets", "currency", "总资产"),
            FieldSpec("asset.cash", "currency", "现金"),
            FieldSpec("asset.market_value", "currency", "持仓市值"),
            FieldSpec("asset.position_ratio_pct", "pct", "仓位比例"),
            FieldSpec("asset.total_profit", "currency", "累计盈亏"),
            FieldSpec("asset.annualized_return_pct", "pct", "年化收益率"),
            FieldSpec("asset.holdings", "json", "持仓列表", citable=False),
            FieldSpec("history.closed_round_count", "count", "已平仓回合数"),
            FieldSpec("history.win_ratio_pct", "pct", "历史胜率"),
            FieldSpec("history.max_profit", "currency", "最大单笔盈利"),
            FieldSpec("history.max_drawdown.mdd_pct", "pct", "最大回撤"),
            FieldSpec("history.top_rounds", "json", "最赚回合", citable=False),
            FieldSpec("history.bottom_rounds", "json", "最亏回合", citable=False),
            FieldSpec("missing", "json", "缺失项", citable=False),
        ),
        key_fields=(
            "asset.total_assets",
            "asset.total_profit",
            "history.win_ratio_pct",
            "history.max_drawdown.mdd_pct",
        ),
    ),
    "builtin.performance_metrics": _contract(
        answers="18 指标的值/状态/样本。",
        excludes="指标口径解释（用 metric_explain）、资产金额（用 portfolio_snapshot）。",
        user_examples=("胜率多少", "最大回撤"),
        params=(
            ParamSpec(
                "period",
                "string",
                "期间 YYYY / YYYY-MM / YYYY-MM-DD..YYYY-MM-DD（单日写成同日区间）",
            ),
            ParamSpec("ids", "array", "指标 id 列表（点分，如 perf.win_rate）"),
            ParamSpec("domain", "string", "指标域：perf/behavior/selection/timing"),
            ParamSpec("benchmark", "string", "基准"),
        ),
        outputs=(
            FieldSpec("items[].metric_id", "text", "指标 id", citable=False),
            FieldSpec("items[].domain", "text", "指标域", citable=False),
            FieldSpec("items[].display_zh", "text", "指标中文名", citable=False),
            FieldSpec("items[].metric_hint_zh", "text", "指标口径提示", citable=False),
            FieldSpec("items[].window.label_zh", "text", "指标口径标签（本期/全年/滚动窗口）"),
            FieldSpec("items[].window_days", "count", "滚动窗口交易日数（非窗口指标为空）"),
            FieldSpec("items[].value", "ratio", "指标值"),
            FieldSpec("items[].unit", "text", "单位", citable=False),
            FieldSpec("items[].status", "text", "可信状态", citable=False),
            FieldSpec("items[].n", "count", "样本量"),
            FieldSpec("items[].reason", "text", "状态原因", citable=False),
            FieldSpec("items[].data_as_of", "date", "数据截止日"),
        ),
        key_fields=("items[].value", "items[].metric_id"),
    ),
    "builtin.metric_explain": _contract(
        answers="指标定义、算法、经验区间、样本。",
        excludes="指标当前数值（用 performance_metrics）。",
        user_examples=("胜率怎么算",),
        params=(
            ParamSpec(
                "metric_id", "string", "指标 id（必填，点分如 perf.win_rate）", required=True
            ),
            ParamSpec("period", "string", "期间"),
        ),
        outputs=(
            FieldSpec("metric_id", "text", "指标 id", citable=False),
            FieldSpec("meaning", "text", "指标含义", citable=False),
            FieldSpec("method", "text", "计算口径", citable=False),
            FieldSpec("conclusion", "text", "经验区间结论", citable=False),
            FieldSpec("sample", "json", "样本情况", citable=False),
            FieldSpec("data_as_of", "date", "数据截止日"),
        ),
        key_fields=("meaning", "method"),
    ),
    "builtin.attribution_summary": _contract(
        answers="为什么赚/亏、因子贡献/残差。",
        excludes="赚了多少金额（用 portfolio_snapshot）、指标数值（用 performance_metrics）。",
        user_examples=("为什么亏",),
        params=(
            ParamSpec("period", "string", "期间"),
            ParamSpec("benchmark", "string", "基准"),
        ),
        outputs=(
            FieldSpec("total_pnl", "currency", "归因区间总盈亏"),
            FieldSpec("base_capital", "currency", "基准资金"),
            FieldSpec("factors[].code", "text", "因子 code", citable=False),
            FieldSpec("factors[].contrib", "currency", "因子贡献"),
            FieldSpec("residual", "currency", "未归因残差"),
            FieldSpec("residual_ratio_pct", "pct", "残差占比"),
            FieldSpec("missing", "json", "缺失项", citable=False),
        ),
        key_fields=("total_pnl", "factors[].contrib", "residual"),
    ),
    "builtin.nav_summary": _contract(
        answers="TWR/净值回撤，以及金额口径期间净收益与银证净转入（可与期初/期末构成桥接）；回撤按日收益复利净值计算，已剔除银证转入转出。",
        excludes="总资产金额（用 portfolio_snapshot）；注意 twr_pct/max_drawdown_pct 是 nav 字段，不是 metric_id。",
        user_examples=("净值/年化多少", "这个月净赚多少"),
        params=(
            ParamSpec("period", "string", "期间"),
            ParamSpec(
                "view",
                "string",
                "证据视图：仅报告编排注入（关闭逐日 points）",
                enum=("default", "report"),
            ),
        ),
        outputs=(
            FieldSpec("summary.latest_total_assets", "currency", "最新总资产"),
            FieldSpec("summary.twr_pct", "pct", "时间加权收益率"),
            FieldSpec(
                "summary.max_drawdown_pct",
                "pct",
                "本期（区间）最大回撤（按日收益复利净值，已剔除银证转入转出与超卖净卖款）",
                nullable=True,
            ),
            FieldSpec(
                "summary.max_drawdown_peak_date",
                "date",
                "回撤峰值日（净值高点；回撤为 0 时为空）",
                nullable=True,
            ),
            FieldSpec(
                "summary.max_drawdown_trough_date",
                "date",
                "回撤谷值日（净值低点；回撤为 0 时为空）",
                nullable=True,
            ),
            FieldSpec("summary.days", "count", "统计天数"),
            FieldSpec("summary.trading_days", "count", "交易日数（按真实 A 股日历）"),
            FieldSpec("summary.non_trading_days", "count", "休市日数（法定节假日）"),
            FieldSpec(
                "summary.pnl",
                "currency",
                "期间净收益 = 期末总资产 − 期初总资产 − 银证净转入 − 其他外部资金流",
                nullable=True,
            ),
            FieldSpec(
                "summary.net_transfer",
                "currency",
                "期间银证净转入（真实资金流水，正=净转入，负=净转出）",
                nullable=True,
            ),
            FieldSpec(
                "summary.net_other_cashflow",
                "currency",
                "期间其他外部资金流（打新资金腿/券商行为回款等）",
                nullable=True,
            ),
            FieldSpec(
                "summary.pnl_begin_source",
                "text",
                "净收益期初来源：snapshot=期间前快照，prev_row=首行前值",
                citable=False,
                nullable=True,
            ),
            FieldSpec(
                "summary.pnl_twr_consistent",
                "json",
                "净收益与区间 TWR 方向是否一致（null=数据不足）",
                nullable=True,
            ),
            FieldSpec("missing", "json", "缺失项", citable=False),
            FieldSpec("period_start", "date", "期间开始日", citable=False),
            FieldSpec("period_end", "date", "期间结束日", citable=False),
            FieldSpec("points", "json", "净值序列点（view=report 时关闭）", citable=False),
        ),
        key_fields=("summary.twr_pct", "summary.max_drawdown_pct", "summary.pnl"),
    ),
    "builtin.benchmark_summary": _contract(
        answers="某期基准（用户设置或显式传入股票代码指定）的区间涨跌幅与最大回撤；也可传入 symbol，只读本地行情缓存做纯计算。",
        excludes="组合自身 TWR/回撤（用 nav_summary）、指标数值（用 performance_metrics）；symbol 模式不联网取数。",
        user_examples=("这个月沪深300涨了多少", "本期基准最大回撤多少", "算一下 510300 本月涨跌"),
        params=(
            ParamSpec(
                "period",
                "string",
                "期间 YYYY / YYYY-MM / YYYY-MM-DD..YYYY-MM-DD（缺省=当月）",
                examples=("2026-11",),
            ),
            ParamSpec(
                "benchmark",
                "string",
                "基准 id（缺省跟随用户设置；不静默回退默认基准）",
                examples=("idx:000300",),
            ),
            ParamSpec(
                "symbol",
                "string",
                "手动行情 symbol（如 idx:000300 / etf:510300 / 600000）；只读本地缓存，不联网取数",
                examples=("idx:000300",),
            ),
        ),
        outputs=(
            FieldSpec("period", "text", "期间", citable=False),
            FieldSpec("symbol", "text", "实际读取的行情 symbol", citable=False),
            FieldSpec("benchmark_id", "text", "生效基准 id", citable=False),
            FieldSpec("benchmark_name", "text", "基准名称", citable=False),
            FieldSpec("return_basis", "text", "收益口径（价格/全收益代理）", citable=False),
            FieldSpec(
                "begin_as_of", "date", "期初基准日（期间开始前最后一个交易日）", citable=False
            ),
            FieldSpec("end_as_of", "date", "期末基准日", citable=False),
            FieldSpec(
                "period_return_pct",
                "pct",
                "期间涨跌幅（期末收盘 / 期初收盘 − 1）",
                nullable=True,
            ),
            FieldSpec(
                "max_drawdown_pct",
                "pct",
                "期间最大回撤（基准收盘序列峰谷）",
                nullable=True,
            ),
            FieldSpec(
                "max_drawdown_peak_date",
                "date",
                "回撤峰值日（回撤为 0 时为空）",
                nullable=True,
            ),
            FieldSpec(
                "max_drawdown_trough_date",
                "date",
                "回撤谷值日（回撤为 0 时为空）",
                nullable=True,
            ),
            FieldSpec("trading_days", "count", "期间基准交易日数"),
            FieldSpec("benchmark_status", "text", "基准行情状态", citable=False),
            FieldSpec("missing", "json", "缺失项", citable=False),
        ),
        key_fields=("period_return_pct", "max_drawdown_pct"),
    ),
    "builtin.sector_exposure": _contract(
        answers="行业/概念分布与集中度。",
        excludes="个股属于什么概念的目录查询。",
        user_examples=("持仓集中在哪些行业",),
        params=(
            ParamSpec(
                "taxonomy",
                "string",
                "板块分类",
                enum=("industry", "concept"),
                enum_labels={"industry": "行业", "concept": "概念"},
            ),
            ParamSpec("period", "string", "期间"),
            ParamSpec("limit", "integer", "返回板块数（1~1000）"),
        ),
        outputs=(
            FieldSpec("sectors", "json", "板块分布", citable=False),
            FieldSpec("sectors[].weight_pct", "pct", "板块权重占比"),
            FieldSpec("concentration.hhi", "ratio", "集中度 HHI"),
            FieldSpec("concentration.effective_n", "count", "有效板块数"),
            FieldSpec("concentration.top1_pct", "pct", "第一大板块占比"),
            FieldSpec("concentration.top3_pct", "pct", "前三大板块占比"),
            FieldSpec("concentration.n_sectors", "count", "板块数"),
            FieldSpec("missing", "json", "缺失项", citable=False),
        ),
        key_fields=("concentration.hhi", "sectors[].weight_pct"),
    ),
    "builtin.data_quality": _contract(
        answers="构建/对账/覆盖状态。",
        excludes="业务数值（金额/指标）。",
        user_examples=("数据可信吗",),
        params=(ParamSpec("period", "string", "期间"),),
        outputs=(
            FieldSpec("build_state.state", "text", "构建状态", citable=False),
            FieldSpec("build_state.last_status", "text", "最近构建结果", citable=False),
            FieldSpec("build_state.data_as_of", "date", "数据截止日"),
            FieldSpec("build_state.rows_count", "count", "行数"),
            FieldSpec("reconciliation.status", "text", "对账状态", citable=False),
            FieldSpec("reconciliation.break_count", "count", "对账断链数"),
            FieldSpec("reconciliation.checked_rows", "count", "对账行数"),
            FieldSpec("missing", "json", "缺失项", citable=False),
        ),
        key_fields=("build_state.state", "reconciliation.break_count"),
    ),
    "builtin.assets_query": _contract(
        answers="每日资产快照明细。",
        excludes="概览结论（用 portfolio_snapshot 更快）。",
        user_examples=("某天资产多少",),
        params=(
            ParamSpec("period", "string", "期间"),
            ParamSpec("date_from", "string", "起日 YYYY-MM-DD"),
            ParamSpec("date_to", "string", "止日 YYYY-MM-DD"),
            ParamSpec("status", "string", "资产状态"),
            ParamSpec("sort", "string", "排序"),
        ),
        outputs=(
            FieldSpec("items[].trade_date", "date", "资产日期"),
            FieldSpec("items[].cash", "currency", "现金"),
            FieldSpec("items[].market_value", "currency", "持仓市值"),
            FieldSpec("items[].total_assets", "currency", "总资产"),
            FieldSpec("items[].holding_cost", "currency", "持仓成本"),
            FieldSpec("items[].unrealized_pnl", "currency", "浮动盈亏"),
            FieldSpec("items[].daily_pnl", "currency", "当日盈亏"),
            FieldSpec("items[].daily_return_pct", "pct", "当日收益率"),
            FieldSpec("items[].holding_count", "count", "持仓只数"),
            FieldSpec("summary.latest_total_assets", "currency", "最新总资产"),
        ),
        key_fields=("items[].total_assets", "summary.latest_total_assets"),
    ),
    "builtin.load_report": _contract(
        answers="读取本人生成的某期月报/年报正文（Markdown）与生成时点，供用户查看或与上期对比。",
        excludes="不生成新报告；不覆盖未生成的期间（返回 not_found）。",
        user_examples=("上个月的月报", "去年年报", "和上期报告对比"),
        params=(
            ParamSpec(
                "type",
                "string",
                "报告类型",
                enum=("monthly", "annual"),
                enum_labels={"monthly": "月报", "annual": "年报"},
                required=True,
            ),
            ParamSpec(
                "period",
                "string",
                "期间：YYYY-MM / YYYY / latest / last_month / prev_year",
                examples=("2026-11", "2025", "last_month"),
                required=True,
            ),
        ),
        outputs=(
            FieldSpec("period", "text", "报告期间", citable=False),
            FieldSpec("generated_at", "date", "生成时点", citable=False),
            FieldSpec("skill_hash", "text", "生成时的模板指纹", citable=False),
            FieldSpec("turn_id", "text", "执行 trace 入口", citable=False),
            FieldSpec("content", "text", "报告正文 Markdown", citable=False),
        ),
        key_fields=("period", "content"),
    ),
    "builtin.docs_search": _contract(
        answers="帮助中心文档片段（操作步骤/功能说明），带文档标题与章节路径，供回答引用出处。",
        excludes="不查用户自己的交易/资产/指标数据（用资产、流水、指标类工具）；不生成新文档。",
        user_examples=("账单导入第三步怎么选类型？", "认知策略的规则覆盖是什么意思"),
        params=(
            ParamSpec(
                "query",
                "string",
                "检索关键词或问题（2~200 字符）",
                examples=("账单导入第三步怎么选类型",),
                required=True,
            ),
            ParamSpec(
                "top_n",
                "integer",
                "返回片段数（1~8，默认 5）",
                default=5,
            ),
        ),
        outputs=(
            FieldSpec("status", "text", "ok|empty|degraded", citable=False),
            FieldSpec("query_chars", "count", "检索词字符数"),
            FieldSpec("hits[].doc_path", "text", "文档仓库相对路径", citable=False),
            FieldSpec("hits[].doc_title", "text", "文档标题", citable=False),
            FieldSpec("hits[].heading_path", "text", "章节路径（含上级标题）", citable=False),
            FieldSpec("hits[].chunk_index", "count", "片段在文档内的 0 基序号", citable=False),
            FieldSpec("hits[].snippet", "text", "片段正文（≤400 字符，不改写）", citable=False),
            FieldSpec("hits[].score_bp", "ratio", "重排分数（标度整数，0~10000）", citable=False),
            FieldSpec("hits[].similarity_bp", "ratio", "向量余弦相似度（标度整数）", citable=False),
            FieldSpec("hit_count", "count", "命中片段数"),
            FieldSpec("citations[].number", "count", "引用序号（与回答 [[n]] 对齐）"),
            FieldSpec("citations[].doc_path", "text", "文档路径", citable=False),
            FieldSpec("citations[].heading_path", "text", "章节路径", citable=False),
            FieldSpec("citations[].chunk_id", "text", "片段 id", citable=False),
            FieldSpec("missing", "json", "缺失项（降级码）", citable=False),
            FieldSpec("data_as_of", "date", "索引数据截止时点", nullable=True),
        ),
        key_fields=("hits[].doc_path", "hits[].heading_path", "hits[].snippet", "hit_count"),
    ),
}


def get_tool_contract(tool_id: str) -> ToolDataContract | None:
    return TOOL_CONTRACTS.get(tool_id)


#: 2026-12-15 临时下线：板块查询与五因子归因工具不再进入 Planner/能力目录。
#: 工具实现（review 包 attribution.py / sectors.py）、契约与 ToolName 保留；
#: 恢复时清空本集合，并把 BUILTIN_SPECS 里对应 `_spec(..., enabled=True)` 即可。
DISABLED_TOOL_IDS: frozenset[str] = frozenset(
    {
        "builtin.attribution_summary",
        "builtin.sector_exposure",
    }
)


def is_tool_enabled(spec: ToolSpec) -> bool:
    """工具是否可被 Planner/能力目录看到（下线名单 + spec.enabled 双保险）。"""
    return spec.enabled and spec.id not in DISABLED_TOOL_IDS


def attach_contracts(specs: Sequence[ToolSpec]) -> tuple[ToolSpec, ...]:
    """把 TOOL_CONTRACTS 按 id 挂到 ToolSpec.contract（内置工具注册时调用）。

    返回新 tuple（ToolSpec 是 frozen，用 replace）；缺失契约的 spec 原样保留。
    """
    out: list[ToolSpec] = []
    for spec in specs:
        contract = TOOL_CONTRACTS.get(spec.id)
        out.append(replace(spec, contract=contract) if contract is not None else spec)
    return tuple(out)


# ── 能力发现（§6，API-120）────────────────────────────────────────

#: 零对话空态与能力面板「建议提问」的**唯一来源**（后端配置，前端同源消费）。
#: 顺序即展示顺序；内容取自 IntentSpec.examples 的精选子集，保证点击后能命中对应意图。
#: 2026-12-15：下线板块/归因工具后，不再推荐「为什么亏」「持仓集中在哪些行业」。
SUGGESTION_CASES: tuple[str, ...] = (
    "本月赚了多少",
    "现在有多少资产",
    "净值/TWR/年化多少",
    "胜率多少",
    "最大回撤",
    "最赚的回合",
    "本月有哪些操作",
    "交易了几次",
    "数据可信吗",
    "账单导入第三步怎么选类型？",
)

#: 系统不给买卖建议时的透明边界文案（能力面板 + 降级引导共用）。
ADVICE_NOTE = "我不能给买卖建议，但能帮你看到数据、风险和历史表现。"


def render_capability_catalog(
    specs: Sequence[ToolSpec] = (),
    *,
    external_tools_enabled: bool = False,
) -> dict[str, Any]:
    """构建能力发现响应体（API-120）：domains + intents + tools + limits + suggestions。

    纯数据拼装（零 I/O）：domains/intents/examples 来自 ``INTENT_CATALOG``，
    tools 来自传入的 ``ToolSpec``（已挂 contract）+ ``TOOL_CONTRACTS``；
    前端能力面板与零对话 chips 消费同一份响应，避免两套文案漂移。
    """
    title_by_id = {spec.id: spec.title for spec in specs}
    available_by_id = {spec.id: not spec.deprecated and is_tool_enabled(spec) for spec in specs}

    domains: list[dict[str, Any]] = []
    for domain in DOMAIN_CATALOG:
        intents = [
            {
                "code": spec.code,
                "label": spec.label,
                "definition": spec.definition,
                # advice 是明确的边界：系统只做数据/风险解释，不给买卖建议。
                "available": spec.code != "advice",
                "examples": list(spec.examples),
            }
            for spec in INTENT_CATALOG
            if spec.domain == domain.code and spec.code != "unknown"
        ]
        domains.append(
            {
                "code": domain.code,
                "label": domain.label,
                "description": domain.description,
                "intents": intents,
            }
        )

    tools: list[dict[str, Any]] = []
    seen: set[str] = set()
    for spec in specs:
        if spec.id in seen:
            continue
        if not is_tool_enabled(spec):
            continue
        contract = spec.contract or TOOL_CONTRACTS.get(spec.id)
        if contract is None:
            continue
        seen.add(spec.id)
        tools.append(
            {
                "tool_id": spec.id,
                "title": spec.title,
                "answers": contract.answers,
                "user_examples": list(contract.user_examples),
                "source": str(spec.source.value),
                "trust": str(spec.trust.value),
                "available": available_by_id.get(spec.id, True),
            }
        )
    # 未传入 specs（如契约自检）时，仍可从 TOOL_CONTRACTS 输出基础工具目录。
    if not tools:
        for tool_id, contract in TOOL_CONTRACTS.items():
            if tool_id in DISABLED_TOOL_IDS:
                continue
            tools.append(
                {
                    "tool_id": tool_id,
                    "title": title_by_id.get(tool_id, tool_id),
                    "answers": contract.answers,
                    "user_examples": list(contract.user_examples),
                    "source": "builtin",
                    "trust": "local",
                    "available": True,
                }
            )

    return {
        "domains": domains,
        "tools": tools,
        "limits": {
            "can_advice": False,
            "advice_note": ADVICE_NOTE,
            "external_tools_enabled": external_tools_enabled,
        },
        "suggestions": list(SUGGESTION_CASES),
    }


__all__ = [
    "ADVICE_NOTE",
    "CAPABILITY_CATALOG",
    "CONSTRAINTS_SCHEMA",
    "CONSTRAINT_KEYS",
    "DISABLED_TOOL_IDS",
    "DOMAIN_CATALOG",
    "INTENT_CATALOG",
    "SUGGESTION_CASES",
    "TOOL_CONTRACTS",
    "CapabilitySpec",
    "ConstraintSpec",
    "DomainSpec",
    "FieldSpec",
    "IntentSpec",
    "MetricCatalogEntry",
    "ParamSpec",
    "ToolDataContract",
    "attach_contracts",
    "get_capability",
    "get_constraint",
    "get_intent",
    "get_tool_contract",
    "intent_capabilities",
    "is_tool_enabled",
    "normalize_constraints",
    "render_capability_catalog",
    "render_constraints_for_prompt",
    "render_intent_catalog_for_prompt",
    "render_metric_catalog",
]
