"""审计动作注册表（API-065/066 过滤与写入白名单）。

唯一来源：``AUDIT_ACTIONS``。读取侧的 ``action`` 过滤只接受这里的值；写入侧
保留历史未知值可读（审计是追加日志，不能因为注册表升级而让旧事件消失）。

39 个历史值 = 33 个用户/业务动作（不含 ``import_rule.*``）+ 3 个管理员列规则动作
+ 2 个认证/审计动作 + 1 个画像构建动作；2026-12-18 报告分享 2 个、认知策略 4 个
已计入业务动作。T-CS-16b 追加抽取 1 个 + 规则 4 个；T-CS-17a 追加画像 1 个。
"""

from __future__ import annotations

from typing import Final

from stock_contracts.errors import ApiError, ErrorCode

AUDIT_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        # 账户与认证
        "account.delete",
        "auth.email_code.send",
        "auth.login",
        "auth.logout",
        "auth.password_reset",
        "auth.register",
        # 对话
        "chat.conversation.delete",
        # 导入
        "import.commit",
        "import.mapping_revoked",
        "import.revoke",
        # 回合洞察
        "round_insights.refresh",
        # 设置
        "settings.patch",
        "settings.reset_bill_data",
        # 报告分享（2026-12-18）
        "report.share.create",
        "report.share.revoke",
        # 人物画像分享（2026-12-28）
        "persona.share.create",
        "persona.share.revoke",
        # 认知策略（2026-12-18，P1 文档 CRUD）
        "strategy.archive",
        "strategy.activate",
        "strategy.create",
        "strategy.version.create",
        # 认知策略抽取与规则（2026-12-19，T-CS-16b）
        "strategy.extract",
        "strategy.rule.confirm",
        "strategy.rule.create",
        "strategy.rule.reject",
        "strategy.rule.update",
        # 认知策略画像（2026-12-19，T-CS-17a）
        "persona.build",
        # 通用提示词模板（2026-12-28，迁移 0040）
        "prompt_template.update",
        "prompt_template.revert",
        # PAT
        "token.create",
        "token.revoke",
        # 流水
        "trade.delete",
        "trade.restore",
        "trade.update",
        # 超卖人工修订
        "trade.revision.delete",
        "trade.revision.upsert",
        # 交易理由
        "trade_reason.delete",
        "trade_reason.write",
        # 管理员列规则
        "import_rule.created",
        "import_rule.updated",
        "import_rule.deleted",
        # 本期新增
        "auth.login_failed",
        "audit.admin_read",
    }
)


def is_registered_action(value: str) -> bool:
    """是否为已注册审计动作（区分大小写）。"""
    return value in AUDIT_ACTIONS


def require_registered_action(value: str) -> str:
    """校验读取侧 action 过滤值；未注册 → 422 ``VALIDATION_ERROR``。"""
    if not is_registered_action(value):
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=f"未知审计动作 {value!r}",
        )
    return value


__all__ = ["AUDIT_ACTIONS", "is_registered_action", "require_registered_action"]
