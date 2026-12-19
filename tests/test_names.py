"""命名规则：用例沿用 desk 的 tidy，结果要一致。"""
import pytest

from tidy import names


@pytest.mark.parametrize(
    "src, want",
    [
        ("A.PDF", "A.pdf"),
        ("照片.JPEG", "照片.jpg"),
        ("报价(终).xlsx", "报价（终）.xlsx"),
        ("Report (final).pdf", "Report_(final).pdf"),
        ("01 一层平面图.pdf", "01_一层平面图.pdf"),
        ("清单 2.xlsx", "清单.xlsx"),
        ("清单的副本.xlsx", "清单.xlsx"),
        ("方案_最终版.docx", "方案.docx"),
        ("Windows 10 指南.pdf", "Windows_10_指南.pdf"),
        ("清单2023.04.11.xlsx", "清单20230411.xlsx"),
        ("清单_2023-4-1.xlsx", "清单_20230401.xlsx"),
        ("账单_2026年9月.pdf", "账单_202609.pdf"),
        ("日志_2023.13.40.xlsx", "日志_2023.13.40.xlsx"),
        ("手册_V2.pdf", "手册_v2.0.pdf"),
        ("介绍_v01.pdf", "介绍_v1.0.pdf"),
        ("手册 版本2.1.pdf", "手册_v2.1.pdf"),
        ("手册_v2.1.0.pdf", "手册_v2.1.0.pdf"),
        ("清单_v1.2_20260911.xlsx", "清单_20260911_v1.2.xlsx"),
        ("清单_v1.2_说明.xlsx", "清单_v1.2_说明.xlsx"),
        ("S7805C-VSU配置.xlsx", "S7805C-VSU配置.xlsx"),
        ("清单（青鸟）_202611.xlsx", "清单（青鸟）_202611.xlsx"),
        ("a__b_.pdf", "a_b.pdf"),
    ],
)
def test_file_name(src, want):
    assert names.file_name(src) == want


def test_category_tags_only_when_asked():
    assert names.file_name("【合同】采购.docx", category_tags=True) == "采购.docx"
    assert names.file_name("【合同】采购.docx") == "【合同】采购.docx"
    assert names.file_name("【广州】项目_报价.xlsx", category_tags=True) == "【广州】项目_报价.xlsx"


@pytest.mark.parametrize(
    "src, want",
    [
        ("【广州】凯乐石", "广州_凯乐石"),
        ("美林 C馆", "美林_C馆"),
        ("A｜B", "A_B"),
        ("20261126_投标", "2026-11-26_投标"),
        ("2026.11.26 投标", "2026-11-26_投标"),
        ("2026-11-26_投标", "2026-11-26_投标"),
        ("广州_项目_20260101", "广州_项目_20260101"),
        ("资料 2", "资料"),
    ],
)
def test_dir_name(src, want):
    assert names.dir_name(src) == want


def test_book_name_only_spaces():
    assert names.book_name("Clean Code (2nd).pdf") == "Clean_Code_(2nd).pdf"
    assert names.book_name("书 副本.epub") == "书_副本.epub"


def test_version_key():
    assert names.version_key("清单_v1.5.XLSX") == ("清单.xlsx", (1, 5))
    assert names.version_key("清单.xlsx") is None


def test_warnings():
    assert names.warnings("会议_4月11日.docx") == ["日期缺年份"]
    assert names.warnings("中健中科侨森_简介.pdf") == ["公司名写法"]
    assert names.warnings("ZJZK_报价单.xlsx") == ["公司名写法"]
    for right in ("ZJZK-XF100_企业技术要求_v2.0.docx", "zjzkcloud.com_域名证书.png"):
        assert names.warnings(right) == []
    assert names.warnings("2026年4月11日.docx") == []


STATUS = ("盖章", "已签", "已审核", "待确认")


@pytest.mark.parametrize(
    "src, want",
    [
        ("承诺书（盖章）.pdf", "承诺书_盖章.pdf"),
        ("中健中科_承诺书（盖章）_v1.0.pdf", "中健中科_承诺书_v1.0_盖章.pdf"),
        ("一号楼_合同_已签_20261105.docx", "一号楼_合同_20261105_已签.docx"),
        ("一号楼_待确认清单.xlsx", "一号楼_待确认清单.xlsx"),  # a status word inside a slot is no status
    ],
)
def test_status_goes_last(src, want):
    assert names.file_name(src, status=STATUS) == want


def test_status_left_alone_without_words():
    assert names.file_name("承诺书（盖章）.pdf") == "承诺书（盖章）.pdf"
