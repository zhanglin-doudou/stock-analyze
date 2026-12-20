"""基准（benchmark）契约常量与纯形状工具（设计 v1.3 §3/§4）。

本模块只放**零依赖、零 I/O**的常量与纯函数，供 core / platform / review / api 共享：

* 类型化标的 id：``idx:000300`` / ``etf:510300`` / ``stock:600519``；
* 历史别名（``hs300_tr`` 等）只用于解析存量设置，不参与搜索；
* 日历基准（``CALENDAR_BENCHMARK_ID``）与收益基准（用户设置）严格分离；
* L3 覆盖、新鲜度与日历陈旧阈值集中在此，避免各处散落魔数。

红线：任何消费方都**不得**把无法解析的用户基准静默替换成 ``hs300_tr``；只有 PUT /
恢复默认才改变 id。
"""

from __future__ import annotations

from typing import Final

# ── 系统默认与日历基准 ────────────────────────────────────────
#: 从未设置基准时的默认值（历史别名，指向 ETF 价格代理）。
DEFAULT_USER_BENCHMARK_ID: Final = "hs300_tr"
#: 交易日历语义固定使用的宽基；**永不跟随**用户收益基准。
CALENDAR_BENCHMARK_ID: Final = "hs300_tr"

# ── 历史别名（迁移 seed，source=legacy）──────────────────────
#: 别名 → (类别, 原始代码, 行情键 bar_symbol, 名称, return_basis)。
LEGACY_BENCHMARKS: Final[dict[str, tuple[str, str, str, str, str]]] = {
    "hs300_tr": ("index", "000300", "510300", "沪深300（全收益代理）", "price_proxy"),
    "zz500_tr": ("index", "000905", "510500", "中证500（全收益代理）", "price_proxy"),
    "csi1000_tr": ("index", "000852", "512100", "中证1000（全收益代理）", "price_proxy"),
}
LEGACY_BENCHMARK_IDS: Final[tuple[str, ...]] = tuple(LEGACY_BENCHMARKS)
#: 别名 → 行情键（历史别名在 live 下用对应 ETF 价格代理）。
LEGACY_BENCHMARK_BAR_SYMBOLS: Final[dict[str, str]] = {
    alias: spec[2] for alias, spec in LEGACY_BENCHMARKS.items()
}

# ── 枚举（持久化为 text，应用层校验）──────────────────────────
BENCHMARK_KINDS: Final[tuple[str, ...]] = ("index", "etf", "stock")
BENCHMARK_RETURN_BASES: Final[tuple[str, ...]] = ("total_return", "price", "price_proxy")
#: `BenchmarkRef.status` 统一枚举（设置页/看板/净值共用，L-r3-07）。
BENCHMARK_STATUSES: Final[tuple[str, ...]] = (
    "ok",
    "unavailable",
    "stale",
    "delisted",
    "not_found",
    "catalog_missing",
    "catalog_stale",
)
#: 目录同步状态机（`market.instrument_sync_state.status`）。
CATALOG_SYNC_STATUSES: Final[tuple[str, ...]] = ("ok", "stale", "failed", "catalog_missing")
#: 各目录 dataset_key。
CATALOG_DATASET_KEYS: Final[tuple[str, ...]] = ("catalog_index", "catalog_etf", "catalog_stock")

# ── L3 覆盖 / 新鲜度 / 日历阈值（推荐值，D-3 待签）─────────────
L3_WINDOW_DEFAULT: Final = 200
L3_WINDOW_MAX: Final = 500
#: 覆盖阈值（百分比整数）。
L3_COVERAGE_MIN_PCT: Final = 90
#: 短账户下限：有效可绘制点 < 该值不可设。
MIN_L3_DAYS: Final = 20
#: 新鲜度容忍：最近行情日 ≥ 最近已完成交易日 − N 个交易日。
L3_FRESH_TOLERANCE_TD: Final = 5
#: 日历陈旧阈值：本地日历最后交易日 < 最近已完成交易日 − N 个交易日才降级。
CALENDAR_STALE_TD: Final = 10

# ── 看板口径版本 ──────────────────────────────────────────────
CHART_DEFINITION_VERSION: Final = "chart-1.0"

#: 允许的 typed id 前缀 → kind。
_TYPED_PREFIX_KIND: Final[dict[str, str]] = {"idx": "index", "etf": "etf", "stock": "stock"}


def typed_kind(instrument_id: str) -> str | None:
    """``idx:000300`` → ``index``；非法前缀返回 ``None``。"""
    prefix, sep, code = instrument_id.partition(":")
    if not sep or not code:
        return None
    return _TYPED_PREFIX_KIND.get(prefix)


def typed_code(instrument_id: str) -> str | None:
    """typed id 的代码段；非 typed id 返回 ``None``。"""
    prefix, sep, code = instrument_id.partition(":")
    if not sep or not code or prefix not in _TYPED_PREFIX_KIND:
        return None
    return code


def is_legacy_benchmark(instrument_id: str) -> bool:
    return instrument_id in LEGACY_BENCHMARKS


def is_searchable_benchmark_id(instrument_id: str) -> bool:
    """历史别名不参与搜索，但仍可解析。"""
    return not is_legacy_benchmark(instrument_id)


def make_instrument_id(kind: str, code: str) -> str:
    """``(kind, code)`` → 类型化 id；用于目录写入与测试。"""
    prefix = {"index": "idx", "etf": "etf", "stock": "stock"}[kind]
    return f"{prefix}:{code}"


def bar_symbol_for(instrument_id: str, *, kind: str | None = None) -> str:
    """行情键：别名 → 代理 ETF；``idx:*`` → 自身；ETF/个股 → 原 6 位代码。"""
    if instrument_id in LEGACY_BENCHMARK_BAR_SYMBOLS:
        return LEGACY_BENCHMARK_BAR_SYMBOLS[instrument_id]
    resolved_kind = kind or typed_kind(instrument_id)
    if resolved_kind == "index" or instrument_id.startswith("idx:"):
        return instrument_id
    code = typed_code(instrument_id)
    return code if code is not None else instrument_id


__all__ = [
    "BENCHMARK_KINDS",
    "BENCHMARK_RETURN_BASES",
    "BENCHMARK_STATUSES",
    "CALENDAR_BENCHMARK_ID",
    "CALENDAR_STALE_TD",
    "CATALOG_DATASET_KEYS",
    "CATALOG_SYNC_STATUSES",
    "CHART_DEFINITION_VERSION",
    "DEFAULT_USER_BENCHMARK_ID",
    "L3_COVERAGE_MIN_PCT",
    "L3_FRESH_TOLERANCE_TD",
    "L3_WINDOW_DEFAULT",
    "L3_WINDOW_MAX",
    "LEGACY_BENCHMARKS",
    "LEGACY_BENCHMARK_BAR_SYMBOLS",
    "LEGACY_BENCHMARK_IDS",
    "MIN_L3_DAYS",
    "bar_symbol_for",
    "is_legacy_benchmark",
    "is_searchable_benchmark_id",
    "make_instrument_id",
    "typed_code",
    "typed_kind",
]
