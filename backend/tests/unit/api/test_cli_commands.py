"""CLI 子命令白名单冒烟（防止 build_parser/_dispatch 已加但 COMMANDS 漏登记）。"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

from stock_api.cli import COMMANDS, _catalog_blocked_codes, build_parser, main


def _subcommand_choices(parser: argparse.ArgumentParser) -> set[str]:
    action = next(item for item in parser._actions if isinstance(item, argparse._SubParsersAction))
    return set(action.choices)


def test_commander_whitelist_covers_every_subcommand() -> None:
    parser = build_parser()
    assert set(COMMANDS) == _subcommand_choices(parser)


def test_sync_instruments_and_benchmark_registered() -> None:
    assert "sync-instruments" in COMMANDS
    assert "sync-benchmark" in COMMANDS
    parser = build_parser()
    assert parser.parse_args(["sync-instruments", "--dry-run"]).command == "sync-instruments"
    assert parser.parse_args(["sync-benchmark", "--dry-run"]).command == "sync-benchmark"


def test_sync_instruments_dry_run_does_not_keyerror(capsys: object) -> None:
    # 回归：修复前 COMMANDS 未登记 → main() 抛 KeyError。
    assert main(["sync-instruments", "--dry-run"]) == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "sync-instruments" in captured.out


class _StubSession:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self._rows = rows

    async def scalars(self, _stmt: object) -> list[SimpleNamespace]:
        return self._rows


async def test_sync_market_catalog_filter_skips_delisted_and_unsearchable() -> None:
    rows = [
        SimpleNamespace(code="600001", is_active=False, is_searchable=True),
        SimpleNamespace(code="600002", is_active=True, is_searchable=False),
        SimpleNamespace(code="600003", is_active=True, is_searchable=True),
        # 同码同时有退市行与在市行 → 仍可同步，不误杀。
        SimpleNamespace(code="600004", is_active=False, is_searchable=True),
        SimpleNamespace(code="600004", is_active=True, is_searchable=True),
    ]
    blocked = await _catalog_blocked_codes(
        _StubSession(rows), ["600001", "600002", "600003", "600004", "600005"]
    )
    # 600005 目录未覆盖（场外基金等）→ 不跳过。
    assert blocked == {"600001": "退市", "600002": "不可搜索"}


async def test_sync_market_catalog_filter_empty_codes() -> None:
    assert await _catalog_blocked_codes(_StubSession([]), []) == {}
