"""防回退守卫：`TOOL_PLATFORM_ENABLED` 已于 2026-12-18 下线，工具平台是唯一工具链。

2026-12-19 的 `ca6d22e8` 曾把旧版 config/worker/api/delivery 文件整份提交回来，
让开关以默认 `False` 复活：报告生成在部署前提处 100% 失败（工具平台未启用），
聊天也退回 legacy `_tools_for()`。此用例锁住「开关不得复活」。
"""

from __future__ import annotations

from pathlib import Path

from stock_platform.config import Settings

_BACKEND = Path(__file__).resolve().parents[3]
_SOURCE_GLOBS = ("packages/*/src/**/*.py", "services/*/src/**/*.py")
_FORBIDDEN = ("TOOL_PLATFORM_ENABLED", "tool_platform_enabled")


def test_settings_has_no_tool_platform_flag() -> None:
    assert "tool_platform_enabled" not in Settings.model_fields
    aliases = {field.alias for field in Settings.model_fields.values()}
    assert "TOOL_PLATFORM_ENABLED" not in aliases


def test_sources_do_not_reference_tool_platform_flag() -> None:
    offenders: list[str] = []
    for pattern in _SOURCE_GLOBS:
        for path in _BACKEND.glob(pattern):
            text = path.read_text(encoding="utf-8")
            if any(token in text for token in _FORBIDDEN):
                offenders.append(str(path.relative_to(_BACKEND)))
    assert offenders == []


def test_report_handler_has_no_tool_platform_gate() -> None:
    handler = _BACKEND / "services/worker/src/stock_worker/handlers.py"
    assert "工具平台未启用" not in handler.read_text(encoding="utf-8")
