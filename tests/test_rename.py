"""改名：旧规则的结果不变（FILES 和期望值来自 desk），再加引用、固定、已签合同和撤销。"""
import json
import zipfile

import pytest
from conftest import tree

Z = "中健中科｜ZJZK/"
Q = Z + "02_合同模板与框架协议/报价/"
FILES = [
    "AGENTS.md", "Icon\r", "散落.pdf", Z + "04_产品交付包/消防系统主库重置语句的副本.sql", Z + "04_产品交付包/交付文档.md", Z + "04_产品交付包/交付文档.pdf",
    *(Q + f"底价清单_v{v}.xlsx" for v in ("1.3", "1.5", "1.10")), Q + "加盟清单.xlsx", Q + "加盟清单_v1.0.xlsx",
    Z + "02_合同模板与框架协议/合同/【合同】采购.docx",
    *(Z + "05_宣传推广/" + n for n in ("平台_v1.1.pdf", "平台_v1.1.pptx", "介绍 V2.pdf", "介绍 V2.pptx", "方案 2.docx", "方案.docx", "A.PDF")),
    "归档｜Archive/广州_酒家/03 三层平面图_布局1.dwg",
    "归档｜Archive/广州_美林C馆/美林C馆巡检/客户(美林C馆)_设备(S7805C)_巡检时间(2021.06.18-09.55).doc",
    "归档｜Archive/广州_美林C馆/核心/客户(美林C馆)_设备(S7805C)_IP(1.1.1.1)_报告.doc",
    "归档｜Archive/【广州】凯乐石/设备 清单.xlsx", "归档｜Archive/广州_笔记/说明.md", "归档｜Archive/广州_笔记/pics/a b.png",
    "柴鹿科技｜Chailu/08_报销/已报销/打车发票(233.44)/票 1.pdf", "杂项/x.pdf",
]


@pytest.fixture
def work(home, put):
    root = home / "old"
    for rel in FILES:
        put(root / rel, rel)
    put(root / "归档｜Archive/广州_笔记/说明.md", "![x](pics/a b.png)")
    return root


@pytest.fixture
def plan(tidy, work):
    def go(root=work):
        d = json.loads(tidy("rename", "--root", f"work={root}", "-n", "--json"))
        rel = lambda p: p.removeprefix(f"{root}/")  # noqa: E731
        return {(rel(s["从"]), rel(s["到"])) for r in d["改动"] for s in r["步骤"]}, {(rel(x["文件"]), x["原因"]) for x in d["没动"]}
    return go


def test_same_results_as_before(plan):
    ops, notes = plan()
    touched = {a for a, _ in ops}
    assert {(Q + "底价清单_v1.3.xlsx", Q + "旧版本/底价清单_v1.3.xlsx"), (Q + "底价清单_v1.5.xlsx", Q + "旧版本/底价清单_v1.5.xlsx"),
            (Z + "02_合同模板与框架协议/合同/【合同】采购.docx", Z + "02_合同模板与框架协议/合同/采购.docx"),
            (Z + "05_宣传推广/介绍 V2.pdf", Z + "05_宣传推广/介绍_v2.0.pdf"), (Z + "05_宣传推广/介绍 V2.pptx", Z + "05_宣传推广/介绍_v2.0.pptx"),
            (Z + "05_宣传推广/A.PDF", Z + "05_宣传推广/A.pdf"), ("归档｜Archive/【广州】凯乐石", "归档｜Archive/广州_凯乐石"),
            ("归档｜Archive/【广州】凯乐石/设备 清单.xlsx", "归档｜Archive/【广州】凯乐石/设备_清单.xlsx")} == ops
    for rel in FILES:
        if rel.endswith((".sql", ".dwg", ".doc")) or "报销" in rel or "pics" in rel or "交付文档" in rel or "平台_" in rel:
            assert rel not in touched
    assert {("散落.pdf", "根目录散落文件"), ("杂项", "顶层目录不是「中文｜English」")} <= notes
    assert any(p.endswith("加盟清单.xlsx") and "并存" in w for p, w in notes) and any(p.endswith("方案 2.docx") and "重名" in w for p, w in notes)


def test_run_then_undo(tidy, work):
    before = tree(work)
    root = f"work={work}"
    d = json.loads(tidy("rename", "--root", root, "-y", "--json"))
    assert d["已执行"] and not d["没做"] and (work / "归档｜Archive/广州_凯乐石/设备_清单.xlsx").exists()
    assert (work / Q / "旧版本/底价清单_v1.3.xlsx").exists()
    again = json.loads(tidy("rename", "--root", root, "-y", "--json"))
    assert again["改动"] == []
    tidy("undo", d["操作"], "-y")
    assert tree(work) == before


def test_preview_and_no_confirmation_change_nothing(tidy, work):
    before = tree(work)
    tidy("rename", "--root", f"work={work}", "-n")
    tidy("rename", "--root", f"work={work}", code=3)
    tidy("rename", "--root", f"work={work}", "-n", "-y")
    assert tree(work) == before


def workbook(path, *targets):
    rels = "".join(f'<Relationship Id="r{n}" Target="{t}" TargetMode="External"/>' for n, t in enumerate(targets))
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/_rels/sheet1.xml.rels", f"<Relationships>{rels}</Relationships>")


def test_excel_links_hold_names(plan, home, put):
    proj = home / "r/甲｜A/01_客户项目/广州_项目"
    put(proj / "设备 照片/现场 1.JPEG")
    put(proj / "其他 资料/现场 1.JPEG")
    workbook(proj / "设备台账_v1.0.xlsx", "%E8%AE%BE%E5%A4%87%20%E7%85%A7%E7%89%87/%E7%8E%B0%E5%9C%BA%201.JPEG", "https://example.com/x")
    touched = {a for a, _ in plan(home / "r")[0]}
    assert not any("设备 照片" in t for t in touched) and any(t.endswith("其他 资料") for t in touched)


@pytest.mark.parametrize("doc, text", [("说明.md", "[看](图 (1)/a 1.pdf)"), ("说明.md", "[看]: <图 (1)/a 1.pdf>"), ("页.html", '<a href="图%20(1)/a%201.pdf">x</a>'), ("说明.md", "[[a 1]]")])
def test_links_in_pages_hold_files(plan, home, put, doc, text):
    put(home / "r/甲｜A/资料/图 (1)/a 1.pdf")
    put(home / "r/甲｜A/资料" / doc, text)
    ops, notes = plan(home / "r")
    assert not any(a.endswith("a 1.pdf") for a, _ in ops)
    assert "[[" in text or not any("图 (1)" in a for a, _ in ops)  # 目录名也在链接里


def test_generated_page_does_not_bind(plan, home, put):
    put(home / "r/甲｜A/资料/a 1.pdf")
    put(home / "r/甲｜A/资料/索引.md", "<!-- 自动生成 -->\n[看](<a 1.pdf>)")
    assert any(a.endswith("a 1.pdf") for a, _ in plan(home / "r")[0])


def test_signed_and_project_deals_stay(plan, home, put):
    for rel in ("甲｜A/资料/采购 合同 已签.pdf", "甲｜A/01_客户项目/广州_楼/报价 单.xlsx"):
        put(home / "r" / rel)
    put(home / "r/甲｜A/资料/方案 书.docx")
    ops, notes = plan(home / "r")
    assert {b for _, b in ops} == {"甲｜A/资料/方案_书.docx"} and len(notes) == 2


def test_hand_renamed_is_kept_and_asked(tidy, home, put):
    f = put(home / "Work/甲｜A/资料/方案.docx")
    tidy("rename", "-n")
    f.rename(f.with_name("方案 我改的.docx"))
    assert "你固定的名字" in tidy("rename", "-n") or "方案_我改的" not in tidy("rename", "-n")
    tidy("rename", "-y")
    assert f.with_name("方案 我改的.docx").exists()
    q = json.loads(tidy("ask", "--json"))
    assert len(q) == 1 and q[0]["可选"] == ["keep", "rename"]
    tidy("ask", q[0]["编号"], "rename", "-y")
    assert f.with_name("方案_我改的.docx").exists()
    tidy("rename", "-y")
    assert json.loads(tidy("ask", "--json")) == []


def test_own_renames_and_undo_are_not_manual(tidy, home, put):
    put(home / "Work/甲｜A/资料/方案 书.docx")
    tidy("rename", "-n")
    op = json.loads(tidy("rename", "-y", "--json"))["操作"]
    tidy("rename", "-n")
    tidy("undo", op, "-y")
    tidy("rename", "-n")
    assert json.loads(tidy("ask", "--json")) == []


def test_desk_renames_are_not_manual(tidy, home, put):
    import sqlite3

    f = put(home / "Work/甲｜A/资料/方案.docx")
    tidy("rename", "-n")
    db = home / ".local/state/tidy/state.db"
    db.parent.mkdir(parents=True)
    new = f.with_name("方案 二.docx")
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE journal (id INTEGER PRIMARY KEY, src TEXT, dst TEXT)")
        con.execute("INSERT INTO journal (src, dst) VALUES (?, ?)", (str(f), str(new)))
    f.rename(new)
    before = db.read_bytes()
    tidy("rename", "-n")
    assert json.loads(tidy("ask", "--json")) == [] and db.read_bytes() == before


def test_books_keep_their_titles(tidy, home, put):
    put(home / "Documents/知识｜Knowledge/书籍/技术/Deep Learning 2016.11 v2.pdf")
    put(home / "Documents/知识｜Knowledge/网络工程/AC 排查 (v3.0).pdf")
    put(home / "Documents/密钥｜Vault.dmg")
    tidy("rename", "-y")
    assert (home / "Documents/知识｜Knowledge/书籍/技术/Deep_Learning_2016.11_v2.pdf").exists()
    assert not (home / "Documents/知识｜Knowledge/网络工程/AC 排查 (v3.0).pdf").exists()


def test_chain_of_names_never_overwrites(tidy, home, put):
    put(home / "Work/甲｜A/资料/a b.pdf", "一")
    put(home / "Work/甲｜A/资料/a_b.pdf", "二")
    assert "重名" in tidy("rename", "-y")
    assert (home / "Work/甲｜A/资料/a b.pdf").read_text() == "一" and (home / "Work/甲｜A/资料/a_b.pdf").read_text() == "二"
