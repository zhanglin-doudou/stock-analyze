"""迁移 0039 的 pgvector 前置校验（AC-11：缺扩展立即失败且提示可操作）。

不连数据库：用桩替换 alembic `op`，只验证 fail-fast 分支与正常分支的调用序列。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[3] / "migrations" / "versions" / "0039_kb_helpdocs.py"
)

pytestmark = pytest.mark.no_db


class _Result:
    def __init__(self, value: object) -> None:
        self._value = value

    def first(self) -> object:
        return self._value


class _Bind:
    def __init__(self, *, installed: bool, available: bool) -> None:
        self._installed = installed
        self._available = available

    def execute(self, statement: Any) -> _Result:
        sql = str(statement)
        if "pg_extension" in sql:
            return _Result(1 if self._installed else None)
        return _Result(1 if self._available else None)


class _Op:
    def __init__(self, bind: _Bind, *, create_error: Exception | None = None) -> None:
        self._bind = bind
        self._create_error = create_error
        self.executed: list[str] = []

    def get_bind(self) -> _Bind:
        return self._bind

    def execute(self, statement: Any) -> None:
        if self._create_error is not None:
            raise self._create_error
        self.executed.append(str(statement))


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0039_kb_helpdocs", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_missing_extension_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_migration()
    op = _Op(_Bind(installed=False, available=False))
    monkeypatch.setattr(module, "op", op)

    with pytest.raises(RuntimeError, match="pgvector"):
        module.upgrade()
    assert op.executed == []


def test_create_extension_permission_denied_has_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_migration()
    op = _Op(_Bind(installed=False, available=True), create_error=PermissionError("denied"))
    monkeypatch.setattr(module, "op", op)

    with pytest.raises(RuntimeError, match=r"superuser|DBA"):
        module._ensure_vector_extension()


def test_existing_extension_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_migration()
    op = _Op(_Bind(installed=True, available=True))
    monkeypatch.setattr(module, "op", op)

    module._ensure_vector_extension()
    assert op.executed == []


def test_create_extension_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_migration()
    op = _Op(_Bind(installed=False, available=True))
    monkeypatch.setattr(module, "op", op)

    module._ensure_vector_extension()
    assert op.executed == ["CREATE EXTENSION IF NOT EXISTS vector"]
