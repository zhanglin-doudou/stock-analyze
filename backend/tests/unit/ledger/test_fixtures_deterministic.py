"""G5：seed/demo 夹具必须字节确定，否则每次 seed 都会产生 git diff。"""

from __future__ import annotations

import hashlib
import io
import json
from collections import Counter, defaultdict

from openpyxl import load_workbook
from stock_api import cli
from stock_ledger.fixtures import (
    E2E_BILL_MONTHS,
    generate_broken_bill,
    generate_e2e_bill,
    generate_huatai_bill,
    generate_market_quotes,
)
from stock_platform.config import REPO_ROOT

E2E_BILL_FIXTURE = REPO_ROOT / "fixtures" / "market" / "bill_e2e_12m.xlsx"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _e2e_rows(data: bytes) -> list[tuple[object, ...]]:
    workbook = load_workbook(io.BytesIO(data), read_only=True)
    return list(workbook.active.iter_rows(values_only=True))[1:]


def test_generate_huatai_bill_is_byte_deterministic() -> None:
    first = generate_huatai_bill(seed=42, months=3, count=120)
    second = generate_huatai_bill(seed=42, months=3, count=120)
    assert first == second
    assert len(first) > 0


def test_generate_broken_bill_is_byte_deterministic() -> None:
    assert generate_broken_bill(seed=7, months=1, count=30) == generate_broken_bill(
        seed=7, months=1, count=30
    )


def test_generate_market_quotes_is_byte_deterministic() -> None:
    assert _sha(generate_market_quotes()) == _sha(generate_market_quotes())


def test_generate_e2e_bill_is_byte_deterministic() -> None:
    assert generate_e2e_bill() == generate_e2e_bill()


def test_e2e_bill_covers_twelve_months_and_five_symbols_without_oversell() -> None:
    rows = _e2e_rows(generate_e2e_bill())
    months = {str(row[0])[:6] for row in rows}
    assert len(months) == E2E_BILL_MONTHS
    assert {row[1] for row in rows} == {"000001", "000858", "300750", "601318", "600519"}
    assert Counter(row[3] for row in rows)["证券卖出"] == 60

    holdings: dict[str, int] = defaultdict(int)
    for row in rows:
        quantity = int(str(row[4]))
        if row[3] == "证券买入":
            holdings[str(row[1])] += quantity
        else:
            assert holdings[str(row[1])] >= quantity, f"{row[1]} 超卖"
            holdings[str(row[1])] -= quantity


def test_tracked_e2e_bill_matches_generator() -> None:
    assert E2E_BILL_FIXTURE.read_bytes() == generate_e2e_bill()


def test_market_quotes_cover_e2e_symbols_and_window() -> None:
    payload = json.loads(generate_market_quotes())
    e2e_symbols = {"000001", "000858", "300750", "601318", "600519"}
    assert e2e_symbols.issubset(payload["series"])
    assert payload["benchmark"] == "hs300_tr"
    assert payload["as_of"] == "2026-09-30"
    for symbol in e2e_symbols:
        dates = [row["date"] for row in payload["series"][symbol]]
        assert dates[0] <= "2025-07-01", f"{symbol} 未覆盖 12 个月账单区间"
        assert dates == sorted(dates)
    moutai = {row["date"]: row["close"] for row in payload["series"]["600519"]}
    assert moutai["2026-06-30"] == "1706.200000"


def test_write_market_fixtures_does_not_overwrite_existing(tmp_path, monkeypatch) -> None:
    """已存在的夹具不得重写（openpyxl 版本差异会改 xlsx docProps 字节 → 脏工作区）。"""
    monkeypatch.setattr(cli, "MARKET_DIR", tmp_path / "market")
    paths = cli.write_market_fixtures()
    assert all(path.exists() for path in paths.values())
    sentinel = b"user-provided-bytes"
    paths["bill"].write_bytes(sentinel)
    quotes_before = paths["quotes"].read_bytes()
    cli.write_market_fixtures()
    assert paths["bill"].read_bytes() == sentinel
    assert paths["quotes"].read_bytes() == quotes_before


def test_write_market_fixtures_regenerates_missing_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "MARKET_DIR", tmp_path / "market")
    paths = cli.write_market_fixtures()
    paths["bill"].unlink()
    cli.write_market_fixtures()
    assert paths["bill"].read_bytes() == generate_huatai_bill(seed=42, months=3, count=120)


def test_write_e2e_bill_skips_existing_and_regenerates_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "MARKET_DIR", tmp_path / "market")
    path = cli._write_e2e_bill()
    assert path.read_bytes() == generate_e2e_bill()
    path.write_bytes(b"sentinel")
    cli._write_e2e_bill()
    assert path.read_bytes() == b"sentinel"
    path.unlink()
    cli._write_e2e_bill()
    assert path.read_bytes() == generate_e2e_bill()
