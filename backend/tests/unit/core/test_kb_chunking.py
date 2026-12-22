"""core 文档切片单测（T-HC-02，设计 §3.3）。

金标独立构造：真实文档的标题路径与首句由人工从
``docs/user-guide/2026-11-18-bill-import-guide.md`` 摘录，不拿实现输出回填。
"""

from __future__ import annotations

import hashlib
import itertools
from pathlib import Path

import pytest
from stock_core.kb.chunking import (
    DEFAULT_MAX_CHARS,
    Chunk,
    chunk_document,
    split_sections,
)
from stock_core.kb.normalize import normalize

_REPO_ROOT = Path(__file__).resolve().parents[4]
_BILL_GUIDE = _REPO_ROOT / "docs" / "user-guide" / "2026-11-18-bill-import-guide.md"


def _content(title: str, heading_path: str, body: str) -> str:
    prefix = f"【{title} · {heading_path}】" if heading_path else f"【{title}】"
    return f"{prefix}\n{body}"


def test_empty_document_returns_no_chunk() -> None:
    assert chunk_document("标题", "") == ()
    assert chunk_document("标题", "\n\n\n") == ()


def test_section_paths_and_preamble() -> None:
    text = (
        "引言第一段。\n\n"
        "# 文档标题\n\n"
        "## 4. 流程\n\n内容甲。\n\n"
        "### 4.1 第一步\n\n内容乙。\n\n"
        "## 5. 其他\n\n内容丙。\n"
    )
    assert split_sections(text) == [
        ("", "引言第一段。"),
        ("4. 流程", "内容甲。"),
        ("4. 流程 > 4.1 第一步", "内容乙。"),
        ("5. 其他", "内容丙。"),
    ]

    chunks = chunk_document("标题", text)
    assert [chunk.chunk_index for chunk in chunks] == [0, 1, 2, 3]
    assert [chunk.heading_path for chunk in chunks] == [
        "",
        "4. 流程",
        "4. 流程 > 4.1 第一步",
        "5. 其他",
    ]
    assert chunks[0].content == "【标题】\n引言第一段。"
    assert chunks[2].content == "【标题 · 4. 流程 > 4.1 第一步】\n内容乙。"


def test_h1_resets_heading_stack() -> None:
    text = "## A\n\n甲。\n\n# 新文档\n\n## A2\n\n乙。\n"
    assert [path for path, _body in split_sections(text)] == ["A", "A2"]


def test_heading_requires_space_after_hashes() -> None:
    text = "#无空格\n\n正文。\n"
    assert split_sections(text) == [("", "#无空格\n\n正文。")]


def test_chunk_metadata_is_self_consistent() -> None:
    chunks = chunk_document("标题", "## 节\n\n正文。\n")
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.char_len == len(chunk.content)
    assert chunk.content_sha256 == hashlib.sha256(chunk.content.encode("utf-8")).hexdigest()


def test_tail_piece_merged_into_previous() -> None:
    body_a = "甲" * 90
    body_b = "乙" * 30
    text = f"## 节\n\n{body_a}\n\n{body_b}\n"
    chunks = chunk_document("标题", text, max_chars=120, min_chars=60, overlap_chars=20)
    assert len(chunks) == 1
    assert chunks[0].content == _content("标题", "节", f"{body_a}\n\n{body_b}")
    # 合并允许略超上限（尾片本身 < min_chars）。
    assert chunks[0].char_len > 120


def test_tail_piece_kept_when_large_enough() -> None:
    body_a = "甲" * 90
    body_b = "乙" * 30
    text = f"## 节\n\n{body_a}\n\n{body_b}\n"
    chunks = chunk_document("标题", text, max_chars=120, min_chars=20, overlap_chars=20)
    assert len(chunks) == 2
    assert chunks[1].content.endswith(body_b)


def test_single_small_section_is_not_merged_across_sections() -> None:
    text = "## 大节\n\n" + "甲" * 300 + "\n\n## 小节\n\n短内容。\n"
    chunks = chunk_document("标题", text, max_chars=400, min_chars=200)
    assert [chunk.heading_path for chunk in chunks] == ["大节", "小节"]


def test_long_paragraph_split_with_overlap() -> None:
    paragraph = "甲乙丙丁戊己庚辛壬癸。" * 30
    text = f"## 节\n\n{paragraph}\n"
    chunks = chunk_document("标题", text, max_chars=100, min_chars=10, overlap_chars=10)
    assert len(chunks) > 1
    bodies = [chunk.content.split("\n", 1)[1] for chunk in chunks]
    assert sum(len(body) for body in bodies) > len(paragraph)
    for prev, nxt in itertools.pairwise(bodies):
        assert prev[-10:] == nxt[:10]


def test_long_paragraph_split_without_overlap() -> None:
    paragraph = "甲乙丙丁戊己庚辛壬癸。" * 30
    text = f"## 节\n\n{paragraph}\n"
    chunks = chunk_document("标题", text, max_chars=100, min_chars=10, overlap_chars=0)
    bodies = [chunk.content.split("\n", 1)[1] for chunk in chunks]
    assert "".join(bodies) == paragraph


def test_early_sentence_end_falls_back_to_hard_cut() -> None:
    """句末落在切片前半段时不采用，避免切出过短片。"""
    paragraph = "短。" + "甲" * 200
    chunks = chunk_document(
        "标题", f"## 节\n\n{paragraph}\n", max_chars=100, min_chars=10, overlap_chars=0
    )
    first_body = chunks[0].content.split("\n", 1)[1]
    budget = 100 - len("【标题 · 节】") - 1
    assert len(first_body) == budget
    assert first_body == paragraph[:budget]


def test_normal_paragraph_flushed_before_long_paragraph() -> None:
    text = f"## 节\n\n短段。\n\n{'甲' * 200}\n"
    chunks = chunk_document("标题", text, max_chars=100, min_chars=10, overlap_chars=0)
    assert len(chunks) >= 2
    assert chunks[0].content.endswith("短段。")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"max_chars": 0}, "max_chars"),
        ({"max_chars": 100, "min_chars": 101}, "min_chars"),
        ({"max_chars": 100, "min_chars": -1}, "min_chars"),
        ({"max_chars": 100, "min_chars": 10, "overlap_chars": 100}, "overlap_chars"),
    ],
)
def test_invalid_parameters_raise(kwargs: dict[str, int], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        chunk_document("标题", "## 节\n\n正文。\n", **kwargs)


def test_real_bill_guide_golden() -> None:
    """人工摘录金标：§4.1~§4.5 各自成片，标题路径与首句与原文一致。"""
    assert _BILL_GUIDE.is_file()
    text = normalize(_BILL_GUIDE.read_text(encoding="utf-8"))
    chunks = chunk_document("账单导入用户指南", text)
    assert chunks
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.char_len == len(chunk.content) for chunk in chunks)

    by_heading = {chunk.heading_path: chunk for chunk in chunks}
    expected_first_sentences = {
        "4. 五步导入流程 > 4.1 第 1 步：上传": "1. 选择「券商模板」：不确定时先用「自动识别」。",
        "4. 五步导入流程 > 4.2 第 2 步：列对应": "页面会把账单的每一列列出来，并给出系统建议：",
        "4. 五步导入流程 > 4.3 第 3 步：账单类型": (
            "系统会把摘要相近的行归成类型，并给出建议分类。"
            "系统建议只做预填，不会自动通过；你需要核对后整步确认。"
        ),
        "4. 五步导入流程 > 4.4 第 4 步：确认导入": "确认页会显示：",
        "4. 五步导入流程 > 4.5 第 5 步：导入结果": ("提交后先显示任务进度，完成后显示批次结果："),
    }
    for heading_path, first_sentence in expected_first_sentences.items():
        chunk = by_heading.get(heading_path)
        assert chunk is not None, heading_path
        assert chunk.content == _content(
            "账单导入用户指南", heading_path, chunk.content.split("\n", 1)[1]
        )
        assert chunk.content.split("\n", 1)[1].startswith(first_sentence)
        assert chunk.char_len <= DEFAULT_MAX_CHARS + 220


def test_real_bill_guide_chunking_is_stable() -> None:
    text = normalize(_BILL_GUIDE.read_text(encoding="utf-8"))
    first = chunk_document("账单导入用户指南", text)
    second = chunk_document("账单导入用户指南", text)
    assert first == second
    assert all(isinstance(chunk, Chunk) for chunk in first)
