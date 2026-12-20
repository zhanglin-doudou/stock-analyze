"""CLI 子命令白名单冒烟（防止 build_parser/_dispatch 已加但 COMMANDS 漏登记）。"""

from __future__ import annotations

import argparse

from stock_api.cli import COMMANDS, build_parser, main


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
