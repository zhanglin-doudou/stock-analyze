"""确定性账单生成器（用 FrozenClock，返回 bytes）。

用途：本地演示 / 集成测试需要真实感但又完全可复现的账单。函数只返回 bytes，
落盘与否由调用方决定（例如写入 `settings.fixtures_dir/market/`）。
生成内容刻意包含：买卖混合、资金余额链、1~2 行完全重复行（演示隔离区）、
1 行未知摘要（演示分类隔离），以及一条可选的断链用于对账演示。
"""

from __future__ import annotations

import io
import json
import random
import re
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from openpyxl import Workbook  # type: ignore[import-untyped]  # 第三方 openpyxl 无类型桩
from stock_contracts.clock import FrozenClock
from stock_core.values import Money, Price, Qty, Ratio, money_mul

HEADERS: tuple[str, ...] = (
    "成交日期",
    "证券代码",
    "证券名称",
    "买卖标志",
    "成交数量",
    "成交价格",
    "成交金额",
    "佣金",
    "印花税",
    "其他费",
    "资金余额",
    "摘要",
)

_SECURITIES: tuple[tuple[str, str, int], ...] = (
    ("600519", "贵州茅台", 168_000),  # 价格以“分”为单位（1680.00）
    ("000001", "平安银行", 1_250),
    ("300750", "宁德时代", 21_300),
    ("601318", "中国平安", 4_800),
    ("000858", "五粮液", 14_600),
)

_KNOWN_SUMMARIES: tuple[str, ...] = ("证券买入", "证券卖出", "红利入账", "利息归本", "银行转证券")
_UNKNOWN_SUMMARY = "未知业务XYZ"

_ANCHOR = "2026-06-30T08:00:00+08:00"  # 冻结时点：生成结果与真实时间无关


def _amount(qty: int, price_cents: int) -> Money:
    return money_mul(Qty.from_decimal(Decimal(qty)), Price.from_decimal(Decimal(price_cents) / 100))


def _fees(amount: Money, side: str) -> tuple[Money, Money, Money]:
    commission = Money.from_decimal(amount.to_decimal() * Decimal("0.00025"))
    stamp_tax = (
        Money.from_decimal(amount.to_decimal() * Decimal("0.0005"))
        if side == "sell"
        else Money.zero()
    )
    return commission, stamp_tax, Money.zero()


def _build_rows(seed: int, months: int, count: int, *, break_at: int | None) -> list[list[str]]:
    rng = random.Random(seed)
    clock = FrozenClock(_ANCHOR)
    today = clock.business_today()
    span_days = 30 * months
    start = today - timedelta(days=span_days)

    balance = Money.from_str("100000.00")
    rows: list[list[str]] = []
    for index in range(count):
        offset = int(index * span_days / max(count - 1, 1))
        trade_date = start + timedelta(days=offset)
        if trade_date > today:
            trade_date = today
        code, name, base_cents = _SECURITIES[index % len(_SECURITIES)]
        price_cents = base_cents + rng.randint(-40, 40)
        side = "sell" if rng.random() < 0.4 else "buy"
        side_label = "证券卖出" if side == "sell" else "证券买入"
        quantity = rng.choice((100, 200, 300, 500, 1_000))
        amount = _amount(quantity, price_cents)
        commission, stamp_tax, other_fee = _fees(amount, side)

        fees = commission + stamp_tax + other_fee
        delta = Money(0) - (amount + fees) if side == "buy" else amount - fees
        balance = balance + delta
        shown_balance = balance
        if break_at is not None and index == break_at:
            shown_balance = balance + Money.from_str("100.00")
            balance = shown_balance

        if index == count - 3:
            summary = _UNKNOWN_SUMMARY
        else:
            summary = _KNOWN_SUMMARIES[index % len(_KNOWN_SUMMARIES)]

        rows.append(
            [
                trade_date.strftime("%Y%m%d"),
                code,
                name,
                side_label,
                str(quantity),
                str(Money(price_cents)),
                str(amount),
                str(commission),
                str(stamp_tax),
                str(other_fee),
                str(shown_balance),
                summary,
            ]
        )

    # 完全重复行（1~2 行）：解析阶段应被隔离为 DUPLICATE_IN_FILE
    if rows:
        duplicate_count = 1 + (seed % 2)
        for offset in range(duplicate_count):
            source = rows[min(offset, len(rows) - 1)]
            rows.append(list(source))

    return rows


_XLSX_FIXED_TIME = datetime(2026, 1, 1, tzinfo=UTC)  # 固定文档/zip 时间戳，保证字节可复现


def _to_xlsx_bytes(rows: list[list[str]]) -> bytes:
    """xlsx bytes：内容 + docProps + zip 条目时间戳全部固定，重复生成字节一致。

    openpyxl 默认把 `created/modified` 与 zip member 的 mtime 写成当前时间，
    会让 `seed-demo`/`demo-p1` 每次重写 fixtures 产生 git diff。这里统一固定，
    使夹具既是内容确定性的也是字节确定性的。
    """
    workbook = Workbook()
    workbook.properties.creator = "stock-analyze-fixtures"
    workbook.properties.created = _XLSX_FIXED_TIME
    workbook.properties.modified = _XLSX_FIXED_TIME
    sheet = workbook.active
    sheet.title = "对账单"
    sheet.append(list(HEADERS))
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)

    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    normalized = io.BytesIO()
    with zipfile.ZipFile(normalized, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            entry = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = info.external_attr
            data = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                # openpyxl 在 save() 时会把 modified 覆盖成当前时间，必须最后再钉死。
                data = re.sub(
                    rb"<dcterms:modified[^>]*>.*?</dcterms:modified>",
                    b'<dcterms:modified xmlns:dcterms="http://purl.org/dc/terms/" '
                    b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                    b'xsi:type="dcterms:W3CDTF">2026-01-01T00:00:00Z</dcterms:modified>',
                    data,
                )
            target.writestr(entry, data)
    source.close()
    return normalized.getvalue()


def generate_huatai_bill(seed: int, *, months: int = 3, count: int = 120) -> bytes:
    """生成账单（xlsx bytes）：买卖混合 + 资金余额链 + 重复行 + 未知摘要。"""
    return _to_xlsx_bytes(_build_rows(seed, months, count, break_at=None))


def generate_broken_bill(seed: int, *, months: int = 1, count: int = 30) -> bytes:
    """生成对账断链账单：在中间某行把资金余额写错 100.00，用于对账演示。"""
    return _to_xlsx_bytes(_build_rows(seed, months, count, break_at=max(1, count // 2)))


# ── E2E 全量账单（12 个自然月、5 只证券、买卖配对、盈亏混合）──────────
# 供 Playwright/端到端环境使用：每月每只证券先买后卖、数量相同（不超卖），
# 卖出价按 (月份 + 证券序号) 奇偶交替 ±，稳定产出 30 个盈利 + 30 个亏损的已平仓回合。
# 全程无随机、无运行时刻戳，重复生成 bytes 完全一致；账单与 API 导入共用同一份文件。

E2E_BILL_START = "2025-07-01"
E2E_BILL_END = "2026-06-30"
E2E_BILL_MONTHS = 12

# (代码, 名称, 2026-01-30 锚点收盘价（分）, 月漂移, 每月数量)
_E2E_SYMBOLS: tuple[tuple[str, str, int, str, int], ...] = (
    ("600519", "贵州茅台", 168_000, "0.0031", 100),
    ("000001", "平安银行", 1_250, "-0.0018", 1_000),
    ("300750", "宁德时代", 21_300, "0.0056", 200),
    ("601318", "中国平安", 4_800, "0.0010", 500),
    ("000858", "五粮液", 14_600, "-0.0012", 300),
)

_E2E_INITIAL_CASH = Money.from_str("1000000.00")
# 2026-01-30 在 12 个月窗口（2025-07 起）里的第 6 个月
_E2E_ANCHOR_MONTH_INDEX = 6


def _e2e_months() -> list[date]:
    start = date.fromisoformat(E2E_BILL_START)
    firsts: list[date] = []
    year, month = start.year, start.month
    for _ in range(E2E_BILL_MONTHS):
        firsts.append(date(year, month, 1))
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return firsts


def _month_business_days(first: date) -> list[date]:
    days: list[date] = []
    cursor = first
    while cursor.month == first.month:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _e2e_price_cents(anchor_cents: int, monthly_drift: str, month_index: int) -> int:
    """按锚点收盘价与月漂移推导当月价格（分，整数）。"""
    delta = month_index - _E2E_ANCHOR_MONTH_INDEX
    grown = Decimal(anchor_cents) * (Decimal("1") + Decimal(monthly_drift)) ** delta
    return int(grown.quantize(Decimal("1")))


def _build_e2e_rows() -> list[list[str]]:
    events: list[tuple[date, str, str, int, str, int]] = []
    for month_index, first in enumerate(_e2e_months()):
        days = _month_business_days(first)
        buy_day = days[min(3, len(days) - 1)]
        sell_day = days[min(15, len(days) - 1)]
        for symbol_index, (code, name, anchor_cents, drift, quantity) in enumerate(_E2E_SYMBOLS):
            buy_cents = _e2e_price_cents(anchor_cents, drift, month_index)
            pnl = Decimal("0.06") if (month_index + symbol_index) % 2 == 0 else Decimal("-0.04")
            sell_cents = int((Decimal(buy_cents) * (Decimal("1") + pnl)).quantize(Decimal("1")))
            events.append((buy_day, code, name, buy_cents, "buy", quantity))
            events.append((sell_day, code, name, sell_cents, "sell", quantity))
            if month_index == E2E_BILL_MONTHS - 1 and symbol_index == 0:
                # 最后一个交易日再买一笔 600519：留 1 个 open 回合与持仓，覆盖资产/看板持仓卡片。
                events.append((days[-1], code, name, buy_cents, "buy", quantity))
    # 资金余额链必须与文件行序一致：先按交易日、证券、买入在前排序，再累计余额。
    events.sort(key=lambda item: (item[0], item[1], 0 if item[4] == "buy" else 1))

    balance = _E2E_INITIAL_CASH
    rows: list[list[str]] = []
    for trade_day, code, name, price_cents, side, quantity in events:
        amount = _amount(quantity, price_cents)
        commission, stamp_tax, other_fee = _fees(amount, side)
        fees = commission + stamp_tax + other_fee
        balance = balance - (amount + fees) if side == "buy" else balance + amount - fees
        rows.append(
            [
                trade_day.strftime("%Y%m%d"),
                code,
                name,
                "证券买入" if side == "buy" else "证券卖出",
                str(quantity),
                str(Money(price_cents)),
                str(amount),
                str(commission),
                str(stamp_tax),
                str(other_fee),
                str(balance),
                "证券买入" if side == "buy" else "证券卖出",
            ]
        )
    # 1 行完全重复（解析阶段进隔离区，覆盖 DUPLICATE_IN_FILE 分支）
    if rows:
        rows.append(list(rows[0]))
    return rows


def generate_e2e_bill() -> bytes:
    """生成 E2E 全量账单（12 个月 × 5 只证券，买卖配对，盈亏混合，确定性 bytes）。"""
    return _to_xlsx_bytes(_build_e2e_rows())


# ── 确定性行情夹具（G4：replay 适配器的唯一数据源）─────────────────
# 纯确定性：日期固定、收盘由固定「首日收盘 + 月度漂移」锚点推导、排序固定、
# 不写任何运行时刻戳/随机数；同一解释器重复调用 bytes 完全一致。
# 价格/收益一律定点字符串（价格 10^-6 元、比率 10^-8），生成与读取全链路禁 float。
# 08a（设计 §4.2-4）：由 9 个月末点扩为日频——完整覆盖账单区间（2026-04-01 起）
# + 前向缓冲（至 2026-09-30）；起止仍为旧夹具的 2026-01-30~2026-09-30，与板块夹具
# series 同跨度、同工作日序列，保证买/卖点参考价与行业指数参考日一致。

_SERIES_START = "2025-06-30"
_SERIES_END = "2026-09-30"

# 锚点：既有 2026-01-30~2026-09-30 的月末收盘必须逐位不变（API-032/081/084 金标
# 依赖，如 600519 2026-06-30 = 1706.20）；2026-01-30 之前按同一月漂移反推补齐，
# 使 12 个月 E2E 账单（2025-07 起）也有行情。
_BASE_ANCHOR = "2026-01-30"
_MONTH_END_ANCHORS: tuple[str, ...] = (
    "2025-06-30",
    "2025-07-31",
    "2025-08-29",
    "2025-09-30",
    "2025-10-31",
    "2025-11-28",
    "2025-12-31",
    "2026-01-30",
    "2026-02-27",
    "2026-03-31",
    "2026-04-30",
    "2026-05-29",
    "2026-06-30",
    "2026-07-31",
    "2026-08-31",
    "2026-09-30",
)


def _business_days(start: str, end: str) -> tuple[str, ...]:
    """工作日序列（周一~周五；夹具不考虑节假日，仅供确定性回放）。"""
    cursor = date.fromisoformat(start)
    last = date.fromisoformat(end)
    days: list[str] = []
    while cursor <= last:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return tuple(days)


_MARKET_DATES: tuple[str, ...] = _business_days(_SERIES_START, _SERIES_END)
MARKET_AS_OF: str = _MARKET_DATES[-1]
MARKET_BENCHMARK: str = "hs300_tr"
MARKET_PROVENANCE: str = "deterministic-fixtures/v1"

# (symbol, 2026-01-30 锚点收盘, 月度漂移)：固定参数表，无随机、无时间依赖。
# 既有 4 只与旧夹具参数一致（9 个月末锚点逐位不变）；新增 2 只补齐 E2E 5 只证券。
_MARKET_SERIES_SPEC: tuple[tuple[str, str, str], ...] = (
    (MARKET_BENCHMARK, "3150.20", "0.0042"),
    ("600519", "1680.00", "0.0031"),
    ("000001", "12.50", "-0.0018"),
    ("300750", "213.00", "0.0056"),
    ("601318", "48.00", "0.0010"),
    ("000858", "146.00", "-0.0012"),
)


def _anchor_closes(first_close: str, monthly_drift: str) -> list[Price]:
    """以 2026-01-30 为锚点向前/向后推导月末收盘；向后与旧公式逐位一致。"""
    factor = Decimal("1") + Decimal(monthly_drift)
    base_index = _MONTH_END_ANCHORS.index(_BASE_ANCHOR)
    anchors: list[Price] = [Price.zero()] * len(_MONTH_END_ANCHORS)
    anchors[base_index] = Price.from_str(first_close)
    for index in range(base_index - 1, -1, -1):
        previous = anchors[index + 1].to_decimal() / factor
        anchors[index] = Price.from_decimal(previous.quantize(Decimal("0.01")))
    for index in range(base_index + 1, len(_MONTH_END_ANCHORS)):
        grown = anchors[index - 1].to_decimal() * factor
        anchors[index] = Price.from_decimal(grown.quantize(Decimal("0.01")))
    return anchors


def _market_rows(first_close: str, monthly_drift: str) -> list[dict[str, str]]:
    """按固定日期序列推导一条日线序列（每交易日收盘价与环比收益）。

    口径：先按原月频公式（锚点收盘 × 月漂移^n）算出各月末锚点收盘，
    锚点之间用几何插值补齐工作日——既有月末尾盘逐位一致，扩历史只新增中间点。
    """
    anchors = _anchor_closes(first_close, monthly_drift)
    positions = [_MARKET_DATES.index(day) for day in _MONTH_END_ANCHORS]
    closes: list[Price] = [anchors[0]] * len(_MARKET_DATES)
    for index in range(len(positions) - 1):
        lo, hi = positions[index], positions[index + 1]
        start = anchors[index].to_decimal()
        ratio = anchors[index + 1].to_decimal() / start
        span = hi - lo
        for step in range(span + 1):
            grown = start * (ratio ** (Decimal(step) / Decimal(span)))
            closes[lo + step] = Price.from_decimal(grown.quantize(Decimal("0.01")))

    rows: list[dict[str, str]] = []
    for index, (day, close) in enumerate(zip(_MARKET_DATES, closes, strict=True)):
        daily = (
            Ratio.zero()
            if index == 0
            else Ratio.from_decimal(
                close.to_decimal() / closes[index - 1].to_decimal() - Decimal("1")
            )
        )
        rows.append({"date": day, "close": str(close), "return": str(daily)})
    return rows


def generate_market_quotes() -> bytes:
    """生成确定性行情回放夹具（JSON bytes，可直接落盘 `fixtures/market/quotes.json`）。"""
    series = {
        symbol: _market_rows(first_close, daily_drift)
        for symbol, first_close, daily_drift in _MARKET_SERIES_SPEC
    }
    payload = {
        "schema_version": 1,
        "mode": "replay",
        "benchmark": MARKET_BENCHMARK,
        "as_of": MARKET_AS_OF,
        "provenance": MARKET_PROVENANCE,
        "note": "确定性行情回放夹具（价格/收益一律定点字符串；固定日期与排序，无运行时刻戳）",
        "series": series,
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


__all__ = [
    "E2E_BILL_END",
    "E2E_BILL_MONTHS",
    "E2E_BILL_START",
    "HEADERS",
    "MARKET_AS_OF",
    "MARKET_BENCHMARK",
    "generate_broken_bill",
    "generate_e2e_bill",
    "generate_huatai_bill",
    "generate_market_quotes",
]
