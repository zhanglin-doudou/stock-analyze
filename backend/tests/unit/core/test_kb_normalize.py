"""core 文档规范化与 checksum 单测（T-HC-02，设计 §3.2）。"""

from __future__ import annotations

from stock_core.kb.normalize import checksum, normalize, sha256_hex

#: 金标（独立手算：``printf '账单导入\n' | shasum -a 256``）。
CHECKSUM_ZHANGLAN = "352086a37eb27ec2022d4a17f550232f8f7ecc456f01688b16a80f35c090a11e"
#: ``printf '你好\n' | shasum -a 256``
CHECKSUM_NIHAO = "4e0826721642ed8e3a27e7147538ac7b7013a08fe5ae343a8ef09749b7e5790f"
#: ``printf 'A\n\nB\n' | shasum -a 256``
CHECKSUM_A_B = "c410bfd99c846b9dc84431c34ca7044a1e3e4e33146a8fa105b25577e6188768"


def test_strip_bom_and_crlf() -> None:
    assert normalize("\ufeff第一行\r\n第二行\r") == "第一行\n第二行\n"
    assert normalize("\ufeff\r\n") == ""


def test_strip_trailing_spaces_but_keep_indent() -> None:
    assert normalize("  缩进保留   \n\t制表前缀\t\n") == "  缩进保留\n\t制表前缀\n"


def test_blank_line_compression() -> None:
    # 1~2 个空行保留，连续 ≥3 个压成 1 个。
    assert normalize("A\n\nB\n") == "A\n\nB\n"
    assert normalize("A\n\n\nB\n") == "A\n\n\nB\n"
    assert normalize("A\n\n\n\nB\n") == "A\n\nB\n"
    assert normalize("\n\n\nA\n\n\n\n") == "A\n"


def test_code_fence_content_preserved() -> None:
    raw = "前  \n```\ncode  \n\n\n\nx\n```\n后  \n"
    assert normalize(raw) == "前\n```\ncode  \n\n\n\nx\n```\n后\n"


def test_unclosed_fence_trims_trailing_blank_lines() -> None:
    # 未闭合围栏内的尾部空行仍要丢弃，文末保持单换行。
    assert normalize("```\ncode\n\n\n") == "```\ncode\n"


def test_empty_document() -> None:
    assert normalize("") == ""
    assert normalize("   \n\t\n") == ""


def test_single_trailing_newline() -> None:
    assert normalize("A\n\n\n") == "A\n"
    assert normalize("A") == "A\n"


def test_checksum_golden() -> None:
    assert checksum("账单导入") == CHECKSUM_ZHANGLAN
    assert checksum("账单导入\n") == CHECKSUM_ZHANGLAN
    assert checksum("账单导入\r\n\r\n") == CHECKSUM_ZHANGLAN
    assert checksum("你好  \n") == CHECKSUM_NIHAO
    assert checksum("A\n\n\n\nB") == CHECKSUM_A_B


def test_checksum_sensitive_to_single_char() -> None:
    assert checksum("账单导入") != checksum("账单导人")


def test_sha256_hex_is_raw_hash() -> None:
    assert sha256_hex("账单导入\n") == CHECKSUM_ZHANGLAN
    assert sha256_hex("账单导入") != CHECKSUM_ZHANGLAN
