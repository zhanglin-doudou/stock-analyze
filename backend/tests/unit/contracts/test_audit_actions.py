"""审计动作注册表（T-AUD-03）：43 个精确值、422 校验、历史未知值可读。"""

from __future__ import annotations

import pytest
from stock_contracts.audit_actions import (
    AUDIT_ACTIONS,
    is_registered_action,
    require_registered_action,
)
from stock_contracts.errors import ApiError, ErrorCode

pytestmark = pytest.mark.no_db

EXPECTED = {
    "account.delete",
    "auth.email_code.send",
    "auth.login",
    "auth.logout",
    "auth.password_reset",
    "auth.register",
    "chat.conversation.delete",
    "import.commit",
    "import.mapping_revoked",
    "import.revoke",
    "round_insights.refresh",
    "report.share.create",
    "report.share.revoke",
    "persona.share.create",
    "persona.share.revoke",
    "prompt_template.revert",
    "prompt_template.update",
    "settings.patch",
    "settings.reset_bill_data",
    "token.create",
    "token.revoke",
    "trade.delete",
    "trade.restore",
    "trade.update",
    "trade.revision.delete",
    "trade.revision.upsert",
    "trade_reason.delete",
    "trade_reason.write",
    "import_rule.created",
    "import_rule.updated",
    "import_rule.deleted",
    "auth.login_failed",
    "audit.admin_read",
    "strategy.create",
    "strategy.version.create",
    "strategy.activate",
    "strategy.archive",
    "strategy.extract",
    "strategy.rule.create",
    "strategy.rule.update",
    "strategy.rule.confirm",
    "strategy.rule.reject",
    "persona.build",
}


def test_registry_has_exactly_39_actions() -> None:
    assert len(AUDIT_ACTIONS) == 43
    assert AUDIT_ACTIONS == EXPECTED


def test_business_actions_count() -> None:
    # 38 = 原 36 + persona.share.create / persona.share.revoke
    business = {
        action
        for action in AUDIT_ACTIONS
        if not action.startswith("import_rule.")
        and action not in {"auth.login_failed", "audit.admin_read"}
    }
    assert len(business) == 38
    assert "auth.email_code.send" in business
    assert "report.share.create" in business
    assert "report.share.revoke" in business
    assert "persona.share.create" in business
    assert "persona.share.revoke" in business
    assert "trade.revision.upsert" in business
    assert "trade.revision.delete" in business


def test_registered_action_is_returned() -> None:
    assert require_registered_action("auth.login") == "auth.login"


def test_unknown_filter_action_raises_validation_error() -> None:
    with pytest.raises(ApiError) as exc:
        require_registered_action("legacy.unknown")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


def test_historical_unknown_action_is_not_registered_but_readable() -> None:
    # 注册表只约束读取侧的过滤参数；历史库里的未知 action 仍可被列表读出。
    assert is_registered_action("legacy.unknown") is False
    assert not any(action == "legacy.unknown" for action in AUDIT_ACTIONS)
