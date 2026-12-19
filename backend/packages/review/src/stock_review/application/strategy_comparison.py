"""策略对比应用层（P1，T-CS-17b，设计 v1.5 §9.3/§10.3）。

三种模式：
- `declared`：confirmed 规则声明（阈值/样本）vs 最近一次评估的实际（measured/verdict）；
- `period`：两期间同策略（规则身份 `clause_key + rule_type`）的评估差异；
- `version`：两策略版本的规则与评估差异，只标「口径不同」不判断更好。

约束：
- 只比较同一用户；跨账号/不存在 404。
- 样本不足不输出「变好/变差」；结论只用 `exposure.hhi_equity`，`hhi_total` 仅展示。
- 不改写任何评估结果。
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.strategy_rules import RULE_BY_TYPE

from stock_review.repositories.persona import PersonaRepository
from stock_review.repositories.strategy import StrategyRepository
from stock_review.repositories.strategy_eval import StrategyEvalRepository

_HHI_LABEL = "权益 HHI（结论口径）"
_HHI_TOTAL_LABEL = "含现金 HHI（仅展示）"


def _not_found(detail: str) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, detail=detail)


def _mean(values: list[int]) -> int:
    return sum(values) // len(values)


def _invalid(detail: str) -> ApiError:
    return ApiError(ErrorCode.VALIDATION_ERROR, detail=detail)


def _label(rule_type: str) -> str:
    spec = RULE_BY_TYPE.get(rule_type)
    return spec.label if spec is not None else rule_type


def _result_side(row: dict[str, Any]) -> dict[str, Any]:
    summary = row.get("evidence_summary") or {}
    return {
        "verdict": row["verdict"],
        "measured_units": row["measured_units"],
        "measured_scale": row["measured_scale"],
        "threshold_units": row["threshold_units"],
        "threshold_scale": row["threshold_scale"],
        "threshold_max_units": row["threshold_max_units"],
        "threshold_max_scale": row["threshold_max_scale"],
        "sample_n": int(row["sample_n"]),
        "applicable_n": int(row["applicable_n"]),
        "data_coverage": int(summary.get("data_coverage") or 0),
        "rule_params": row.get("rule_params") or None,
        "status": "insufficient" if row["verdict"] == "insufficient" else "ok",
    }


def _declared_side(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "verdict": None,
        "measured_units": None,
        "measured_scale": None,
        "threshold_units": row["threshold_units"],
        "threshold_scale": row["threshold_scale"],
        "threshold_max_units": row["threshold_max_units"],
        "threshold_max_scale": row["threshold_max_scale"],
        "sample_n": None,
        "applicable_n": None,
        "data_coverage": None,
        "rule_params": row.get("rule_params") or None,
        "status": "ok",
    }


def _delta(a: dict[str, Any], b: dict[str, Any]) -> tuple[int | None, int | None]:
    if (
        a["measured_units"] is None
        or b["measured_units"] is None
        or a["measured_scale"] is None
        or b["measured_scale"] is None
        or a["measured_scale"] != b["measured_scale"]
    ):
        return None, None
    return int(b["measured_units"]) - int(a["measured_units"]), int(b["measured_scale"])


def _rule_items(
    rows_a: dict[tuple[str, str], dict[str, Any]],
    rows_b: dict[tuple[str, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key in sorted(set(rows_a) | set(rows_b)):
        rule_type, clause_key = key
        side_a = _result_side(rows_a[key]) if key in rows_a else None
        side_b = _result_side(rows_b[key]) if key in rows_b else None
        status = "ok"
        note: str | None = None
        if side_a is None or side_b is None:
            status = "insufficient"
            note = "一侧期间没有该规则结果"
        elif side_a["status"] == "insufficient" or side_b["status"] == "insufficient":
            status = "insufficient"
            note = "样本不足，仅展示"
        delta_units, delta_scale = (
            _delta(side_a, side_b) if side_a is not None and side_b is not None else (None, None)
        )
        if status == "ok" and delta_units == 0:
            note = "无差异"
        items.append(
            {
                "key": f"{rule_type}:{clause_key}",
                "label": _label(rule_type),
                "unit": "ratio",
                "a": side_a,
                "b": side_b,
                "delta_units": delta_units,
                "delta_scale": delta_scale,
                "status": status,
                "note": note,
            }
        )
    return items


def _style_sides(values_a: int | None, values_b: int | None) -> dict[str, Any]:
    if values_a is None or values_b is None:
        return {"delta_units": None, "delta_scale": None, "status": "insufficient"}
    return {
        "delta_units": values_b - values_a,
        "delta_scale": 8,
        "status": "ok",
    }


async def _average_exposure(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> tuple[int | None, int | None]:
    rows = await PersonaRepository(session).load_exposures(
        user_id, date_from=period_start, date_to=period_end
    )
    hhi_equity = [row.hhi_equity_units for row in rows if row.hhi_equity_units is not None]
    hhi_total = [row.hhi_total_units for row in rows if row.hhi_total_units is not None]
    return (
        _mean(hhi_equity) if hhi_equity else None,
        _mean(hhi_total) if hhi_total else None,
    )


def _style_item(
    key: str, label: str, a: int | None, b: int | None, *, display_only: bool
) -> dict[str, Any]:
    side = _style_sides(a, b)
    return {
        "key": key,
        "label": label,
        "unit": "ratio",
        "a": {
            "verdict": None,
            "measured_units": a,
            "measured_scale": 8,
            "status": "ok" if a is not None else "insufficient",
        },
        "b": {
            "verdict": None,
            "measured_units": b,
            "measured_scale": 8,
            "status": "ok" if b is not None else "insufficient",
        },
        "delta_units": side["delta_units"],
        "delta_scale": side["delta_scale"],
        "status": side["status"],
        "note": "仅展示，不参与结论" if display_only else "结论口径（hhi_equity）",
    }


async def compare_strategy(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    mode: str,
    strategy_id: uuid.UUID,
    run_id: uuid.UUID | None = None,
    period_a_start: date | None = None,
    period_a_end: date | None = None,
    period_b_start: date | None = None,
    period_b_end: date | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    version_a: int | None = None,
    version_b: int | None = None,
) -> dict[str, Any]:
    strategy_repo = StrategyRepository(session)
    document = await strategy_repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(f"策略文档 {strategy_id} 不存在")
    eval_repo = StrategyEvalRepository(session)

    if mode == "declared":
        if run_id is None:
            raise _invalid("mode=declared 需要 run_id")
        run = await eval_repo.get_run(user_id, run_id)
        if run is None or run["strategy_id"] != strategy_id:
            raise _not_found(f"评估 {run_id} 不存在")
        if run["status"] != "succeeded":
            return {
                "mode": mode,
                "strategy_id": strategy_id,
                "caliber_diff": ["评估尚未成功完成，样本不足"],
                "items": [],
                "conclusion": "样本不足，暂无法对比声明与实际",
                "summary": {"rules": 0, "pass": 0, "violation": 0, "insufficient": 0},
            }
        rows = await eval_repo.results_with_rules(user_id, run_id)
        items: list[dict[str, Any]] = []
        counts = {"pass": 0, "violation": 0, "insufficient": 0, "not_applicable": 0}
        for row in rows:
            actual = _result_side(row)
            declared = _declared_side(row)
            counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
            items.append(
                {
                    "key": f"{row['rule_type']}:{row['clause_key']}",
                    "label": _label(row["rule_type"]),
                    "unit": row.get("unit") or "ratio",
                    "a": declared,
                    "b": actual,
                    "delta_units": None,
                    "delta_scale": None,
                    "status": "insufficient" if actual["status"] == "insufficient" else "ok",
                    "note": "样本不足，仅展示声明" if actual["status"] == "insufficient" else None,
                }
            )
        if counts["violation"]:
            conclusion = "存在与声明不一致的规则（violation）"
        elif counts["pass"] and not counts["insufficient"]:
            conclusion = "实际行为与声明一致（pass）"
        else:
            conclusion = "样本不足，暂无法判断一致性"
        return {
            "mode": mode,
            "strategy_id": strategy_id,
            "caliber_diff": [],
            "items": items,
            "conclusion": conclusion,
            "summary": {
                "rules": len(rows),
                "pass": counts["pass"],
                "violation": counts["violation"],
                "insufficient": counts["insufficient"] + counts["not_applicable"],
            },
        }

    if mode == "period":
        dates = (period_a_start, period_a_end, period_b_start, period_b_end)
        if any(value is None for value in dates):
            raise _invalid("mode=period 需要两个完整期间")
        assert period_a_start and period_a_end and period_b_start and period_b_end
        if period_a_start > period_a_end or period_b_start > period_b_end:
            raise _invalid("period_start 不能晚于 period_end")
        run_a = await eval_repo.latest_succeeded_run_covering(
            user_id,
            strategy_id=strategy_id,
            period_start=period_a_start,
            period_end=period_a_end,
        )
        run_b = await eval_repo.latest_succeeded_run_covering(
            user_id,
            strategy_id=strategy_id,
            period_start=period_b_start,
            period_end=period_b_end,
        )
        return await _compare_runs(
            session,
            user_id=user_id,
            mode=mode,
            strategy_id=strategy_id,
            run_a=run_a,
            run_b=run_b,
            period_a=(period_a_start, period_a_end),
            period_b=(period_b_start, period_b_end),
            eval_repo=eval_repo,
        )

    if mode == "version":
        if version_a is None or version_b is None or period_start is None or period_end is None:
            raise _invalid("mode=version 需要 version_a/version_b 与期间")
        if period_start > period_end:
            raise _invalid("period_start 不能晚于 period_end")
        version_row_a = await strategy_repo.version_by_no(user_id, strategy_id, version_a)
        version_row_b = await strategy_repo.version_by_no(user_id, strategy_id, version_b)
        if version_row_a is None or version_row_b is None:
            raise _not_found("策略版本不存在")
        run_a = await eval_repo.latest_succeeded_run_for_version(
            user_id,
            strategy_id=strategy_id,
            strategy_version_id=version_row_a["version_id"],
            period_start=period_start,
            period_end=period_end,
        )
        run_b = await eval_repo.latest_succeeded_run_for_version(
            user_id,
            strategy_id=strategy_id,
            strategy_version_id=version_row_b["version_id"],
            period_start=period_start,
            period_end=period_end,
        )
        return await _compare_runs(
            session,
            user_id=user_id,
            mode=mode,
            strategy_id=strategy_id,
            run_a=run_a,
            run_b=run_b,
            period_a=(period_start, period_end),
            period_b=(period_start, period_end),
            eval_repo=eval_repo,
        )

    raise _invalid(f"未知对比模式: {mode}")


async def _compare_runs(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    mode: str,
    strategy_id: uuid.UUID,
    run_a: dict[str, Any] | None,
    run_b: dict[str, Any] | None,
    period_a: tuple[date, date],
    period_b: tuple[date, date],
    eval_repo: StrategyEvalRepository,
) -> dict[str, Any]:
    caliber: list[str] = []
    if run_a is None or run_b is None:
        missing = "A 期间" if run_a is None else "B 期间"
        if run_a is None and run_b is None:
            missing = "两个期间"
        return {
            "mode": mode,
            "strategy_id": strategy_id,
            "caliber_diff": [f"{missing}没有覆盖评估（样本不足）"],
            "items": [],
            "conclusion": "样本不足，暂无法对比",
            "summary": {"rules": 0, "changed": 0, "insufficient": 0},
        }
    if run_a["strategy_version_id"] != run_b["strategy_version_id"]:
        caliber.append("策略版本不同（口径可能不同）")
    if (
        run_a["engine_version"] != run_b["engine_version"]
        or run_a["features_version"] != run_b["features_version"]
    ):
        caliber.append("评估引擎/特征版本不同（口径可能不同）")
    if mode == "version":
        caliber.append("两个策略版本口径不同，不判断更好")

    rows_a = {
        (row["rule_type"], row["clause_key"]): row
        for row in await eval_repo.results_with_rules(user_id, run_a["run_id"])
    }
    rows_b = {
        (row["rule_type"], row["clause_key"]): row
        for row in await eval_repo.results_with_rules(user_id, run_b["run_id"])
    }
    items = _rule_items(rows_a, rows_b)

    hhi_equity_a, hhi_total_a = await _average_exposure(
        session, user_id=user_id, period_start=period_a[0], period_end=period_a[1]
    )
    hhi_equity_b, hhi_total_b = await _average_exposure(
        session, user_id=user_id, period_start=period_b[0], period_end=period_b[1]
    )
    items.append(
        _style_item(
            "exposure.hhi_equity", _HHI_LABEL, hhi_equity_a, hhi_equity_b, display_only=False
        )
    )
    items.append(
        _style_item(
            "exposure.hhi_total", _HHI_TOTAL_LABEL, hhi_total_a, hhi_total_b, display_only=True
        )
    )

    changed = sum(
        1 for item in items if item["status"] == "ok" and item["delta_units"] not in (0, None)
    )
    insufficient = sum(1 for item in items if item["status"] == "insufficient")
    if insufficient == len(items):
        conclusion = "样本不足，暂无法对比"
    else:
        pieces: list[str] = []
        if hhi_equity_a is not None and hhi_equity_b is not None:
            if hhi_equity_b > hhi_equity_a:
                pieces.append("权益集中度上升（hhi_equity）")
            elif hhi_equity_b < hhi_equity_a:
                pieces.append("权益集中度下降（hhi_equity）")
            else:
                pieces.append("权益集中度持平（hhi_equity）")
        if mode == "version":
            pieces.append("口径不同，不判断更好")
        elif changed:
            pieces.append(f"{changed} 项指标存在差异")
        else:
            pieces.append("未观察到可判定差异")
        conclusion = "；".join(pieces)
    return {
        "mode": mode,
        "strategy_id": strategy_id,
        "caliber_diff": caliber,
        "items": items,
        "conclusion": conclusion,
        "summary": {
            "rules": len(rows_a) + len(rows_b),
            "changed": changed,
            "insufficient": insufficient,
        },
    }


__all__ = ["compare_strategy"]
