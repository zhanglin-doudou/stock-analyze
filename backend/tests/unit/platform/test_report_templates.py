"""默认报告模板加载器单测（TR-4.1）。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from stock_platform.report_templates import (
    DEFAULT_RELATIVE_DIR,
    TEMPLATE_FILENAMES,
    compute_skill_hash,
    load_default_template,
    load_default_templates,
)

REPO_ROOT = Path(__file__).resolve().parents[4]


def _default_dir() -> Path:
    return REPO_ROOT / DEFAULT_RELATIVE_DIR


def test_default_templates_exist_and_are_non_empty() -> None:
    templates = load_default_templates(_default_dir())
    assert set(templates) == {"monthly", "annual"}
    for template in templates.values():
        assert template.content.strip()
        assert "load_report" in template.content


def test_default_templates_instruct_comparison() -> None:
    monthly = load_default_template(_default_dir(), "monthly")
    annual = load_default_template(_default_dir(), "annual")
    assert "last_month" in monthly.content
    assert "prev_year" in annual.content


def test_skill_hash_is_stable_sha256() -> None:
    monthly = load_default_template(_default_dir(), "monthly")
    expected = "sha256:" + hashlib.sha256(monthly.content.encode("utf-8")).hexdigest()
    assert monthly.skill_hash == expected
    # 再次加载 hash 稳定
    assert load_default_template(_default_dir(), "monthly").skill_hash == expected
    assert compute_skill_hash("abc") == "sha256:" + hashlib.sha256(b"abc").hexdigest()


def test_unknown_type_fails_fast() -> None:
    with pytest.raises(ValueError):
        load_default_template(_default_dir(), "weekly")


def test_missing_file_fails_fast(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        load_default_template(tmp_path, "monthly")


def test_empty_file_fails_fast(tmp_path: Path) -> None:
    (tmp_path / TEMPLATE_FILENAMES["annual"]).write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_default_template(tmp_path, "annual")
