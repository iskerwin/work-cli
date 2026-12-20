"""数智消防项目库的旧功能：从 desk 的 tests/kb 移植，另加保护手写内容和撤销。"""
import os
import sqlite3
from pathlib import Path

import pytest
from openpyxl import Workbook

from kb import cli, legacy

FILES = [
    "01_客户项目/广州_消防项目/方案书_20261001.docx", "01_客户项目/广州_消防项目/设备安装照片/a.jpg", "01_客户项目/广州_消防项目/设备安装照片/b.jpg", "01_客户项目/深圳_网络项目/拓扑.pdf",
    "02_合同模板与框架协议/报价/旧版本/底价清单_v1.4.xlsx", "03_技术资料/安装包/setup.exe", "04_产品交付包/中健中科账号密码.txt", "05_宣传推广/智慧消防/平台介绍_v1.1.pdf", "05_宣传推广/机器人/机器狗.pdf",
    "05_宣传推广/素材/消防泵房.png", "06_培训资料/手册/images/01.png", "06_培训资料/手册/手册.md",
]


@pytest.fixture
def place(tmp_path):
    company = tmp_path / "Work/合成公司"
    for rel in FILES:
        p = company / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    wb = Workbook()
    ws = wb.active
    ws.title = "标准版"
    for row in (["报价清单（标准版）"], ["序号", "产品名称", "产品型号", "产品规格", "单位", "数量", "单价（元）", "合价（元）", "备注说明"], [1, "管理服务器", "ZJZK-XF-MGS", "很长的参数", "台", 1, 8800, 8800, None],
                ["合计", None, None, None, "项", 1, None, 8800, "（50%）1677/月"], ["甲 方（采购人）：", None], [1, "签字行之后不读", None, None, None, None, 1, 1]):
        ws.append(row)
    wb.save(company / "02_合同模板与框架协议/报价/数智消防工程量底价清单_v1.5.xlsx")
    pages = company / "00_数智消防项目库"
    pages.mkdir()
    return company, pages


@pytest.fixture
def old(place, run):
    """旧写法：隐藏的 --company、--kb。"""
    return lambda *a, code=0: run("--company", place[0], "--kb", place[1], *a, *(["-y"] if a and a[0] in ("refresh", "run") else []), code=code)


def test_index(place):
    text = legacy.index(*place)
    assert "方案书_20261001.docx" in text and "### 广州_消防项目" in text and "设备安装照片/（2 个文件）" in text and "a.jpg" not in text
    for absent in ("深圳_网络项目", "旧版本", "setup.exe", "账号密码", "机器狗", "images/01.png"):
        assert absent not in text
    assert "## 方案" in text and "## 素材" in text and "消防泵房.png" in text


def test_prices(place):
    text = legacy.prices(*place)
    assert "底价清单_v1.5.xlsx" in text and "### 标准版" in text
    assert "| 管理服务器 | ZJZK-XF-MGS | 台 | 1 | 8800 | 8800 |  |" in text and "| **合计** |  | 项 | 1 |  | 8800 | （50%）1677/月 |" in text
    assert "很长的参数" not in text and "签字行之后不读" not in text


def test_old_commands(place, old):
    page = place[1] / "首页.md"
    page.write_text("[索引](<资料索引.md#方案>) [断](<../不存在.pdf>)\n")
    old(code=1)
    old("check", code=1)
    assert not (place[1] / "资料索引.md").exists()
    assert "找不到文件：../不存在.pdf" in old("refresh", code=1)
    page.write_text("[索引](<资料索引.md#方案>)\n")
    assert "链接都正常" in old("check")
    assert "链接都正常" in old("run")
    out = old("daily")
    assert "问题 0" in out and (place[1] / "报价速览.md").exists()


LIST = "02_合同模板与框架协议/报价/数智消防工程量底价清单"


def test_link_follows_the_new_version_exactly(place, old):
    """只换真正的链接：反引号、代码块里的同一链接，换行符和其余字节都不动。"""
    for v in ("1.6.xlsx", "1.6.pdf"):
        (place[0] / f"{LIST}_v{v}").write_bytes(b"")
    page = place[1] / "报价.md"
    link = f"](<../{LIST}_v1.4.xlsx>)"
    was = (f"看 [清单{link}，写法是 `[清单{link}`，再看 [一次{link}\r\n``[a`b{link}``\r\n~~~\r\n[例{link}\r\n```\r\n~~~\r\n"
           f"````md\r\n```\r\n[例{link}\r\n```\r\n````\r\n![图{link}\u2028[尾{link}\r\n[没有](<../没有_v1.0.xlsx>)\r\n")
    page.write_bytes(was.encode())
    out = old("refresh", code=1)
    assert out.count("链接改到 数智消防工程量底价清单_v1.6.xlsx") == 3 and "找不到文件：../没有_v1.0.xlsx" in out
    new = link.replace("v1.4", "v1.6")
    want = was.replace(f"[清单{link}，", f"[清单{new}，").replace(f"[一次{link}", f"[一次{new}").replace(f"[尾{link}", f"[尾{new}")
    assert page.read_bytes() == want.encode()


@pytest.mark.parametrize("rel", [
    "01_客户项目/广州_消防项目/说明_v1.0.md", "01_客户项目/广州_消防项目/报价单_v1.0.xlsx", "02_合同模板与框架协议/报价/某客户报价单_v1.0.xlsx", "02_合同模板与框架协议/报价/历史/工程量底价清单_v1.0.xlsx",
    "02_合同模板与框架协议/框架协议_v1.0.docx", "03_技术资料/采购合同_v1.0.pdf", "03_技术资料/已签/附件_v1.0.pdf", "03_技术资料/验收单_盖章_v1.0.pdf"])
def test_settled_files_are_only_reported(place, old, rel):
    """客户项目、历史报价、合同和已签文件有了新版，旧页面也不改指。"""
    new = place[0] / rel.replace("_v1.0", "_v2.0")
    new.parent.mkdir(parents=True, exist_ok=True)
    new.write_text("新版")
    page = place[1] / "旧页.md"
    page.write_text(f"[当时的](<../{rel}>)\n")
    was = page.read_bytes()
    out = old("refresh", code=1)
    assert f"旧页.md:1 找不到文件：../{rel}；属于客户项目、历史报价或合同，没有改，可能是 {new.name}" in out
    assert page.read_bytes() == was


def test_settled_is_judged_through_links(place, old):
    """经软链接绕进客户项目的也算。"""
    target = place[0] / "01_客户项目/广州_消防项目"
    (target / "说明_v2.0.md").write_text("x")
    (place[0] / "03_技术资料/捷径").symlink_to(target)
    page = place[1] / "旧页.md"
    page.write_text("[a](<../03_技术资料/捷径/说明_v1.0.md>)\n")
    was = page.read_bytes()
    assert "没有改" in old("refresh", code=1) and page.read_bytes() == was


def test_heading_must_exist_in_the_new_file(place, old):
    folder = place[0] / "03_技术资料"
    (folder / "手册_v2.0.md").write_text("# 手册\r\n\r\n## 接线\r\n")
    (folder / "图_v2.0.pdf").write_text("x")
    page = place[1] / "页.md"
    page.write_text("[a](<../03_技术资料/手册_v1.0.md#接线>) [b](<../03_技术资料/手册_v1.0.md#调试>) [c](<../03_技术资料/图_v1.0.pdf#page=3>)\n")
    out = old("refresh", code=1)
    assert page.read_text() == "[a](<../03_技术资料/手册_v2.0.md#接线>) [b](<../03_技术资料/手册_v1.0.md#调试>) [c](<../03_技术资料/图_v1.0.pdf#page=3>)\n"
    assert out.count("里没有这个标题，没有改") == 2


def test_nothing_outside_the_company_is_read(place, old, monkeypatch):
    """上级目录、绝对路径、软链接都出不去；外面的文件不读，也不说它在不在。"""
    other = place[0].parent / "别家公司"
    other.mkdir()
    (other / "机密.md").write_text("## 别家标题\n")
    (other / "清单_v2.0.md").write_text("x")
    (place[0] / "03_技术资料/捷径.md").symlink_to(other / "机密.md")
    (place[0] / "03_技术资料/目录").symlink_to(other)
    (place[0] / "03_技术资料/换版_v2.0.md").symlink_to(other / "机密.md")
    page = place[1] / "页.md"
    targets = ["../../别家公司/机密.md#别家标题", "../../别家公司/没有.md", str(other / "机密.md") + "#别家标题", "../03_技术资料/捷径.md#别家标题", "../03_技术资料/目录/清单_v1.0.md"]
    page.write_text("".join(f"[a](<{t}>)\n" for t in targets) + "[b](<../03_技术资料/换版_v1.0.md#别家标题>)\n")
    was, real, seen = page.read_bytes(), Path.read_bytes, []
    monkeypatch.setattr(Path, "read_bytes", lambda p: seen.append(p.resolve()) or real(p))
    out = old("refresh", code=1)
    assert out.count("指向公司文件夹外，没有检查") == len(targets) and "换版_v1.0.md" in out
    assert page.read_bytes() == was and not [p for p in seen if p.is_relative_to(other)]


def test_move_log_cannot_lead_outside(place, old, home, monkeypatch):
    """tidy 的记录指到别家公司：那里的文件夹不列、文件不查。"""
    other = place[0].parent / "别家公司"
    other.mkdir()
    (other / "手册_v2.0.pdf").write_text("x")
    db = home / "xdg/tidy/state.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE journal (id INTEGER PRIMARY KEY, at TEXT, src TEXT, dst TEXT)")
        con.execute("INSERT INTO journal (at, src, dst) VALUES ('', ?, ?)", (str(place[0] / "03_技术资料/手册_v1.0.pdf"), str(other / "手册_v1.0.pdf")))
    (place[1] / "页.md").write_text("[a](<../03_技术资料/手册_v1.0.pdf>)\n")
    seen = []
    for name in ("iterdir", "exists", "is_dir", "is_file"):
        real = getattr(Path, name)
        monkeypatch.setattr(Path, name, lambda p, *a, _r=real, **k: seen.append(p) or _r(p, *a, **k))
    out = old("refresh", code=1)
    assert "找不到文件：../03_技术资料/手册_v1.0.pdf" in out and "v2.0" not in out
    assert seen and not [p for p in seen if p.is_relative_to(other)]


def test_price_list_outside_the_company_is_not_used(place):
    out = place[0].parent / "别家公司"
    (place[0] / "02_合同模板与框架协议/报价").rename(out)
    (place[0] / "02_合同模板与框架协议/报价").symlink_to(out)
    assert "管理服务器" not in legacy.prices(*place)


def test_successor(tmp_path):
    (tmp_path / "清单_v1.4.xlsx").write_text("")
    (tmp_path / "方案_20261101.docx").write_text("")
    assert legacy.successor(tmp_path / "清单_v1.5.xlsx") is None and legacy.successor(tmp_path / "方案_20261001.docx").name == "方案_20261101.docx"


def test_link_follows_what_tidy_moved(place, old, home):
    db = home / "xdg/tidy/state.db"
    db.parent.mkdir(parents=True)
    pairs = [(place[0] / a, place[0] / b) for a, b in (("03_技术资料/手册.pdf", "06_培训资料/主机手册.pdf"), ("01_客户项目/广州_消防项目", "01_客户项目/佛山_消防项目"))]
    pairs[0][0].write_text("x")
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE journal (id INTEGER PRIMARY KEY, at TEXT, src TEXT, dst TEXT)")
        for a, b in pairs:
            a.rename(b)
            con.execute("INSERT INTO journal (at, src, dst) VALUES ('', ?, ?)", (str(a), str(b)))
    was = db.read_bytes()
    (place[1] / "首页.md").write_text("[手册](<../03_技术资料/手册.pdf>)\n[方案](<../01_客户项目/广州_消防项目/方案书_20261001.docx>)\n")
    assert "没有改，可能是 方案书_20261001.docx" in old("refresh", code=1)
    assert (place[1] / "首页.md").read_text() == "[手册](<../06_培训资料/主机手册.pdf>)\n[方案](<../01_客户项目/广州_消防项目/方案书_20261001.docx>)\n"
    assert db.read_bytes() == was


def test_anchors_and_code(tmp_path):
    (tmp_path / "索引.md").write_text("# 索引\n\n## 方案\n\n## 素材 与 图片\n")
    page = tmp_path / "首页.md"
    page.write_text("[a](<索引.md#方案>) [b](<索引.md#素材-与-图片>) [c](索引.md#没有) `[例](<../xxx.xlsx>)` [w](https://x.cn)\n```\n[d](没有.md)\n```\n")
    assert [(l.anchor, why) for l in legacy.links(page) if (why := legacy.problem(l))] == [("没有", "找不到标题 #没有")]


def test_project_overview_is_never_touched(place, old):
    """项目概览归 project：有的不改，没有的不建。"""
    mine = place[0] / "01_客户项目/广州_消防项目/项目概览.md"
    mine.write_text(f"# 旧的\n\n{legacy.MARK}\n[断](没有.md)\n")
    (place[1] / "项目概览.md").write_text("[断](没有.md)\n")
    was = {p: p.read_bytes() for p in place[0].rglob("项目概览.md")}
    old("refresh")
    old("daily")
    assert {p: p.read_bytes() for p in place[0].rglob("项目概览.md")} == was and len(was) == 2


def test_hand_written_and_hand_edited_pages_are_kept(place, old):
    hand = place[1] / "报价速览.md"
    hand.write_text("# 我自己写的\n")
    assert "不是生成的，没有覆盖" in old("refresh", code=1) and hand.read_text() == "# 我自己写的\n"
    made = place[1] / "资料索引.md"
    edited = made.read_text().replace("# 资料索引", "# 资料索引（我加的）")
    made.write_text(edited)
    assert "手改过，没有覆盖" in old("refresh", code=1) and made.read_text() == edited
    made.write_text(f"# 资料索引\n\n{legacy.MARK}：由 `kb` 每天重新生成。旧的说法\n")  # 旧 kb 留下的页照常更新
    old("refresh", code=1)
    assert "kb:校验" in made.read_text()


def test_only_pages_folder_is_written(place, old):
    def snap():
        return {p: p.read_bytes() for p in place[0].rglob("*") if p.is_file() and place[1] not in p.parents}

    was = snap()
    old("refresh")
    assert snap() == was


def test_configured_pages_follow_the_scope(place, run, js, home):
    company, pages = place
    run("config", "library", "合成库", "--dir", home / "库", "--owner", "合成公司", "--yes")
    run("config", "source", "合成库", "--dir", company, "--yes")
    run("config", "set", f"项目库.公司目录={company}", f"项目库.目录={pages}", "--yes")
    (pages / "首页.md").write_text("[断](<没有的资料.md>)\n")
    out = run("refresh", "-y", code=1)
    assert "没有的资料" not in out and "加上它的 --company" in out
    assert "没有的资料" in run("check", "--company", "合成公司", code=1)
    out = run("daily", code=1)
    assert "没有的资料" not in out and "问题 1" in out  # 日志里只有个数
    assert js("find", "管理服务器", "--company", "合成公司")["结果"] == []
    assert js("find", "管理服务器", "--company", "合成公司", "--level", "机密")["共"] >= 1
    assert "刷新项目库页面" not in run("history", "--company", "合成公司")
    run("undo", "--company", "合成公司", "--level", "机密", "--yes")
    assert not (pages / "资料索引.md").exists()


def test_daily_reports_a_crash(run, monkeypatch, home):
    told = []
    monkeypatch.setattr(legacy, "notify", lambda *a: told.append(a))
    monkeypatch.setattr(cli.store, "refresh_all", lambda *_: 1 / 0)
    assert "ZeroDivisionError" in run("daily", code=1) and told


@pytest.mark.parametrize("bad", ["密码：SIMULATION2026", "密码_SIMULATION2026"])
def test_secret_in_names_stays_out_of_pages_and_output(place, old, run, home, bad):
    at = place[0] / "03_技术资料" / bad
    at.mkdir()
    (at / "消防说明.md").write_text("x")
    (place[1] / "首页.md").write_text(f"[a](<../03_技术资料/{bad}/没有.md>)\n")
    out = old("refresh", code=1) + old("check", code=1) + old("daily", code=1)
    assert "SIMULATION2026" not in out and "SIMULATION2026" not in (place[1] / "资料索引.md").read_text()
    assert not any(b"SIMULATION2026" in p.read_bytes() for p in (home / "state").rglob("*") if p.is_file())


def test_same_pages_as_desk(place):
    """和装着的旧实现逐字比较（只去掉末尾的校验行）。"""
    import subprocess

    desk = Path(os.environ.get("KB_DESK_REPO") or Path(__file__).parents[3] / "desk")
    if not (desk / "desk/kb/generate.py").is_file():
        pytest.skip("没有 desk 仓库")
    code = "import sys,pathlib;from desk.kb import generate as g;a=[pathlib.Path(x) for x in sys.argv[1:]];print(g.index(*a)+'\\x1f'+g.prices(*a),end='')"
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"} | {"HOME": str(Path.home()), "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    python = desk / ".venv/bin/python"
    if not python.exists():
        pytest.skip("desk 没有环境")
    done = subprocess.run([str(python), "-c", code, *map(str, place)], cwd=desk, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    ours = legacy.index(*place) + "\x1f" + legacy.prices(*place)
    assert ours.replace(f"`{place[0].name}/`", "X") == done.stdout.replace("`中健中科｜ZJZK/`", "X")
