"""命令走完整流程：报价、合并、定稿、合同、组合、旧命令、模型交接。Office 用替身，真转换在 test_office.py。"""
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from doc import agent, archive, cli, config, convert, db, journal, library


@pytest.fixture
def folder(work):
    return work / "甲公司/01_客户项目/广州_滨江大楼"


@pytest.fixture
def office(monkeypatch):
    """不打开 Office：PDF 给一份文字 PDF，重算原样返回。"""
    from reportlab.pdfgen import canvas
    calls = []

    def fake(data, suffix, to):
        calls.append((suffix, to))
        if to != ".pdf":
            return data
        out = io.BytesIO()
        c = canvas.Canvas(out)
        c.drawString(50, 700, "final")
        c.save()
        return out.getvalue()
    monkeypatch.setattr(convert, "office_bytes", fake)
    return calls


@pytest.fixture
def made(js, folder):
    got = js("quote", "new", "监控报价", "--project", "滨江大楼", "--customer", "示例物业有限公司", "--item", "名称=摄像机,规格型号=C1,单位=台,数量=10,进价=500,进项税率=13%,供应商=秘密供应商",
             "--item", "名称=网线,单位=米,数量=380,进价=2,进项税率=13%", "-y")
    assert got["已执行"]
    return got["编号"]


def edit(path, name, col, value):
    wb = openpyxl.load_workbook(path)
    for ws in wb.worksheets:
        for r in ws.iter_rows():
            if any(c.value == name for c in r):
                ws.cell(r[0].row, col).value = value
                wb.save(path)
                return
    raise AssertionError(name)


def test_quote_writes_two_separate_files(made, folder, run, js):
    names = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()}
    assert names == {"监控报价_报价单_草稿.xlsx", "内部资料/监控报价_底价单.xlsx"} and made == "BJ-202612-001"
    assert "874.00" in run("quote", "show", made) and js("quote", "show", made)["总价"] == "6624"
    text = "".join(library.plain(folder / "监控报价_报价单_草稿.xlsx"))
    assert "秘密供应商" not in text and "进价" not in text
    assert run("check", folder / "监控报价_报价单_草稿.xlsx", "--outgoing")


def test_preview_writes_nothing(run, folder):
    before = sorted(folder.rglob("*"))
    for flag in (["-n"], []):
        run("quote", "new", "x", "--project", "滨江大楼", "--item", "名称=料,数量=1,进价=1", *flag, code=0 if flag else 3)
    assert sorted(folder.rglob("*")) == before and not db.path().exists()


def test_hand_edits_block_then_merge(made, folder, run, js):
    pub, inner = folder / "监控报价_报价单_草稿.xlsx", folder / "内部资料/监控报价_底价单.xlsx"
    edit(pub, "网线", 6, 400)
    kept = pub.read_bytes()
    assert "还没合并" in run("quote", "edit", made, "--set", "折扣=0.9", "-y", code=2) and pub.read_bytes() == kept
    assert "还没合并" in run("finalize", made, "--no-pdf", "-y", code=2)
    edit(inner, "摄像机", 8, 480)
    got = js("quote", "sync", made, "-y")
    assert got["已执行"] and js("quote", "show", made)["总价"] == str(10 * 552 + 920)
    q = js("quote", "show", made)["模型"]
    assert q["成本项"][0]["供应商"] == "秘密供应商" and q["成本项"][1]["数量"] == "400"
    edit(pub, "网线", 6, 410)
    edit(inner, "摄像机", 8, 470)
    run("quote", "sync", made, "-y")
    run("undo", "-y")
    assert js("quote", "show", made)["未合并"] == ["监控报价_报价单_草稿.xlsx", "监控报价_底价单.xlsx"]


def test_conflict_writes_nothing_until_chosen(made, folder, run, js):
    pub, inner = folder / "监控报价_报价单_草稿.xlsx", folder / "内部资料/监控报价_底价单.xlsx"
    edit(pub, "网线", 6, 400)
    wb = openpyxl.load_workbook(inner)
    ws = wb["对外"]
    row = next(c.row for r in ws.iter_rows() for c in r if c.value == "网线")
    ws.cell(row, 7).value = 390
    wb.save(inner)
    before = pub.read_bytes(), inner.read_bytes()
    got = js("quote", "sync", made, "-y", code=1)
    assert got["冲突"][0]["项"] == "L2.数量" and (pub.read_bytes(), inner.read_bytes()) == before
    run("quote", "sync", made, "--resolve", "L2.数量=对外", "-y")
    assert js("quote", "show", made)["模型"]["报价项"][1]["数量"] == "400"


def test_customer_returned_file(made, folder, run, js, tmp_path):
    back = tmp_path / "客户改.xlsx"
    back.write_bytes((folder / "监控报价_报价单_草稿.xlsx").read_bytes())
    edit(back, "摄像机", 7, 560)
    run("quote", "sync", made, back, "-y")
    assert js("quote", "show", made)["模型"]["报价项"][0]["单价"] == "560"


def test_negotiation_and_compare(made, run, js):
    run("quote", "edit", made, "--change", "L1:单价=560", "--set", "目标总价=6400", "-y")
    got = js("quote", "show", made)
    assert got["总价"] == "6400" and got["行"][0]["单价"] == "560"
    assert "6,624.00 → 6,400.00" in run("quote", "compare", made)
    run("quote", "edit", made, "--option", "乙牌:C1:品牌=乙牌,进价=400", "-y")
    assert js("quote", "show", made, "--plan", "乙牌")["行"][0]["品牌"] == "乙牌"
    assert json.loads(run("quote", "expand", made, "--copies", "2", "--json"))[0]["数量"] == "20"


def test_finalize_quote(made, folder, run, office):
    run("finalize", made, "-y")
    assert {p.name for p in folder.glob("*定稿*")} == {"监控报价_报价单_v1_定稿.xlsx", "监控报价_报价单_v1_定稿.pdf"}
    assert archive.find(made)["state"] == "已定稿"
    run("quote", "edit", made, "--set", "折扣=0.5", "-y")
    assert "低于成本" in run("finalize", made, "-y", code=2)
    assert "内部底价" in run("finalize", folder / "内部资料/监控报价_底价单.xlsx", "--kind", "报价", "-y", code=2)
    run("finalize", made, "--kind", "底价", "-y")
    assert [p.parent.name for p in folder.rglob("*底价单_v*定稿*")] == ["内部资料"]


def test_finalize_blocks_leaks(made, folder, run, office):
    f = folder / "方案.docx"
    d = Document()
    d.add_paragraph("本方案进价 100 元")
    d.save(f)
    assert "内部用语" in run("finalize", f, "--kind", "方案", "-y", code=2) and not list(folder.glob("*定稿*"))


def sample(path, rows=4, locked=False):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["客户专用报价表"])
    ws.append(["序号", "名称", "规格型号", "单位", "数量", "单价", "金额"])
    for n in range(rows):
        ws.append([n + 1, None, None, None, None, "=1+1" if locked else None, f"=ROUND(E{n + 3}*F{n + 3},2)"])
        for c in ws[n + 3]:
            c.border = openpyxl.styles.Border(left=openpyxl.styles.Side("thin"))
    ws.append(["合计", None, None, None, None, None, f"=SUM(G3:G{rows + 2})"])
    ws["A1"].font = openpyxl.styles.Font(name="楷体", size=20)
    wb.save(path)
    return path


def test_customer_sample_keeps_format_and_formulas(made, folder, run, js, tmp_path, monkeypatch, office):
    from doc import finalize, quote, quotes, sheets
    f = sample(tmp_path / "样表.xlsx")
    rows = quote.public(quotes.model(archive.find(made)))["行"]
    ws = openpyxl.load_workbook(io.BytesIO(sheets.sample(f.read_bytes(), f.name, rows)[0])).active
    assert [ws["B3"].value, ws["E4"].value, ws["F4"].value, ws["G4"].value, ws["G7"].value] == ["摄像机", 380, 2.3, "=ROUND(E4*F4,2)", "=SUM(G3:G6)"] and ws["A1"].font.name == "楷体"
    assert "重算" in run("finalize", made, "--sample", f, "-y", code=2)  # 替身不重算，合计对不上就不给
    monkeypatch.setattr(finalize, "_same_total", lambda *a: None)
    monkeypatch.setattr(finalize.checks, "run", lambda *a, **k: [])
    run("finalize", made, "--sample", f, "-y")
    for bad, want in ((sample(tmp_path / "b.xlsx", 1), "只有 1 行"), (sample(tmp_path / "c.xlsx", locked=True), "是公式")):
        assert want in run("finalize", made, "--sample", bad, "-y", code=2)


def test_contract_from_quote_to_signature(made, folder, run, js, tmp_path):
    got = js("contract", "new", "设备购销", "--quote", made, "--due", "2027-01-05", "-y")
    no = got["编号"]
    assert no == "HT-202612-001" and got["金额"] == "6624.00" and "质保期" in got["要填"]
    draft = next(folder.glob("*合同_草稿.docx"))
    assert "秘密供应商" not in "".join(library.plain(draft))
    run("contract", "edit", no, "--fill", "质保期=24 个月", "--with", "廉洁", "-y")
    d = Document(draft)
    d.add_paragraph("手工加一句")
    d.save(draft)
    kept = draft.read_bytes()
    assert "手工改过" in run("contract", "edit", no, "--fill", "质保期=12 个月", "-y", code=2) and draft.read_bytes() == kept
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"%PDF signed")
    run("contract", "sign", no, scan, "-y")
    assert archive.find(no)["state"] == "已签署" and (folder / "滨江大楼购销合同_已签.pdf").read_bytes() == b"%PDF signed" and scan.exists()
    assert "补充协议" in run("contract", "edit", no, "--flip", "-y", code=2)
    assert "17 天后到期" in run("contract", "remind")
    more = js("contract", "new", "补充协议", "--project", "滨江大楼", "--party", "示例物业有限公司", "--base", no, "-y")["编号"]
    assert more.startswith("XY-") and "补充" in run("show", more)


def test_paying_side_never_uses_a_customer_quote(made, run):
    assert "付款的甲方" in run("contract", "new", "设备采购", "--quote", made, "-y", code=2)


def test_bundle_fills_gaps_and_updates_only_its_own_drafts(made, folder, run, js):
    assert "开工报告" in run("bundle", "check", "滨江大楼", "--type", "智慧消防", code=1)
    run("bundle", "make", "滨江大楼", "--stage", "施工", "-y")
    f = folder / "滨江大楼_开工报告_草稿.docx"
    assert "示例物业有限公司" in "".join(library.plain(f))
    old = f.read_bytes()
    assert not js("bundle", "make", "滨江大楼", "--stage", "施工", "-y")["已执行"]
    run("contract", "new", "设备购销", "--project", "滨江大楼", "--party", "新客户有限公司", "-y")
    run("bundle", "make", "滨江大楼", "--stage", "施工", "-y")
    assert f.read_bytes() != old and "HT-202612-001" in "".join(library.plain(f))
    d = Document(f)
    d.add_paragraph("人工填写")
    d.save(f)
    kept = f.read_bytes()
    run("contract", "edit", "HT-202612-001", "--fill", "质保期=1 年", "-y")
    run("bundle", "make", "滨江大楼", "--stage", "施工", "-y")
    assert f.read_bytes() == kept


def test_saved_bundle(run, js):
    run("bundle", "save", "小项目", "--stage", "验收", "--remove", "移交清单", "--add", "验收:照片册:按需", "-y")
    assert [r["文件"] for r in js("bundle", "show", "--name", "小项目")] == ["设备安装验收单", "培训验收单", "竣工验收单", "照片册"]


def test_supplier_prices_and_matching(run, js, tmp_path):
    wb = openpyxl.Workbook()
    for r in (["名称", "规格型号", "单位", "数量", "单价"], ["交换机", "S24", "台", 1, 888.5]):
        wb.active.append(r)
    wb.save(tmp_path / "供应商.xlsx")
    run("quote", "price", "--from", tmp_path / "供应商.xlsx", "--supplier", "某供应商", "-y")
    assert "888.5" in run("quote", "price", "交换机")
    no = js("quote", "new", "x", "--item", "名称=交换机,规格型号=S24,单位=台,数量=2", "--match", "-y")["编号"]
    c = js("quote", "show", no)["模型"]["成本项"][0]
    assert (c["进价"], c["供应商"]) == ("888.5", "某供应商")
    no = js("quote", "new", "y", "--item", "名称=交换机,规格型号=S48,单位=台,数量=2", "--match", "-y")["编号"]
    assert js("quote", "show", no)["模型"]["成本项"][0]["进价"] == ""


def test_models_never_start_without_a_terminal(run, tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "launch", lambda *a: pytest.fail("启动了模型"))
    assert "没有启动模型" in run("new", "购销合同", "卖 20 台摄像机")
    assert "建议步骤" in run("ask", "检查这份合同")
    (tmp_path / "底价单.xlsx").write_bytes(b"x")
    assert "内部资料" in run("ask", "看看", tmp_path / "底价单.xlsx", code=2)


def test_model_needs_a_yes(monkeypatch, run):
    started = []
    monkeypatch.setattr(agent, "launch", lambda *a: started.append(a[1]) or 0)
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    run("new", "购销合同", "x", "--agent", "codex", code=3)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    run("new", "购销合同", "x", "--agent", "codex")
    assert started == ["codex"]


def test_settings_scope_and_undo(run, js):
    run("config", "set", "报价系数=1.2", "--company", "甲公司", "-y")
    no = js("quote", "new", "x", "--project", "滨江大楼", "--item", "名称=料,单位=件,数量=1,进价=100", "-y")["编号"]
    assert js("quote", "show", no)["总价"] == "120"
    assert "可选" in run("config", "set", "计税=随便", "-y", code=2)
    op = next(o["id"] for o in journal.operations() if o["title"] == "修改设置")
    run("undo", op, "-y")
    assert config.load().get("报价系数", "甲公司") == "1.15"


# ── 旧命令 ─────────────────────────────

def test_legacy_fill(run, tmp_path):
    assert run("fill", "底价单").lstrip().startswith("{")
    text = run("fill", "购销合同")
    assert re.search(r"^填      合同名称", text, re.M) and re.search(r"^选一项  专用／普通", text, re.M) and re.search(r"^表格列  序号、", text, re.M)
    (tmp_path / "v.json").write_text('{"合同名称": "x"}')
    assert "还有" in run("fill", "购销合同", tmp_path / "a.docx", "--values", tmp_path / "v.json", "-y", code=1) and (tmp_path / "a.docx").is_file()
    assert "没有覆盖" in run("fill", "购销合同", tmp_path / "a.docx", "--values", tmp_path / "v.json", "-y", code=2)
    (tmp_path / "w.json").write_text('{"没有这个": "x"}')
    run("fill", "购销合同", tmp_path / "b.docx", "--values", tmp_path / "w.json", "-y", code=2)
    assert not (tmp_path / "b.docx").exists()
    assert "用 doc use 复制后再填" in run("fill", "通知", code=2)


def test_legacy_fill_precision(run, tmp_path):
    values = {"分项": [{"名称": "材料", "销项税率": 0.13, "明细": [["网线", "", "米", 380, 2, 0.13, 1.15, ""], ["扎带", "", "件", 100, 0.30, 0.13, 1.15, ""]]}]}
    (tmp_path / "v.json").write_text(json.dumps(values, ensure_ascii=False))
    run("fill", "底价单", tmp_path / "a.xlsx", "--values", tmp_path / "v.json", "-y")
    ws = openpyxl.load_workbook(tmp_path / "a.xlsx", data_only=True).worksheets[0]
    seen = [c.value for r in ws.iter_rows() for c in r if isinstance(c.value, (int, float))]
    assert 874 in seen and 34.5 in seen and 0.345 in seen and 908.5 in seen


def test_legacy_use_restyle_form(run, folder, tmp_path):
    run("use", "购销合同", "滨江大楼", "-y")
    assert (folder / "滨江大楼_合同_购销_草稿.docx").is_file()
    assert "没有覆盖" in run("use", "购销合同", "滨江大楼", "-y", code=2)
    run("use", "购销合同", "滨江大楼", "--as", "二期", "-y")
    d = Document()
    d.add_paragraph("一、概况")
    d.save(tmp_path / "a.docx")
    run("restyle", tmp_path / "a.docx", "-y")
    assert (tmp_path / "a_排版.docx").is_file()
    wb = openpyxl.Workbook()
    for r in (["序号", "名称", "规格型号", "单位", "数量"], [1, "烟感", "X", "只", 2]):
        wb.active.append(r)
    wb.save(tmp_path / "设备清单.xlsx")
    run("form", tmp_path / "设备清单.xlsx", tmp_path / "验收.docx", "--acceptance", "设备", "-y")
    assert "烟感" in "".join(library.plain(tmp_path / "验收.docx"))


def test_project_can_still_use_doc(work, folder, tmp_path):
    """照 project/project/external.py 和 docs.py 的调用：先探 --help，再在项目目录里不交互地运行，环境变量也一样。"""
    import os
    state, outputs = tmp_path / "演练", tmp_path / "演练/Outputs/_general"
    env = {k: v for k, v in os.environ.items() if k not in ("DOC_WORK", "DOC_STATE")}
    env |= {"TIDY_WORK": str(work), "PROJECT_ROOT": str(work), "XDG_STATE_HOME": str(state), "TIDY_OUTPUT": str(outputs)}
    exe = str(Path(sys.executable).with_name("doc"))

    def doc(*args):
        kw = {"capture_output": True, "text": True, "env": env, "stdin": subprocess.DEVNULL, "check": False}
        assert subprocess.run([exe, args[0], "--help"], **kw).returncode == 0
        got = subprocess.run([exe, *map(str, args)], cwd=folder, **kw)
        return got.returncode, got.stdout + got.stderr

    env["COLUMNS"] = "32"
    code, out = doc("list")
    assert "报价采购  报价单" in out and "│" not in out
    env.pop("COLUMNS")
    names = [n for line in out.strip().split("\n\n")[0].splitlines() for n in re.split(r"\s{2,}", line.strip())[1:]]
    assert code == 0 and len(names) == 15 and {"购销合同", "报价单", "竣工验收单"} <= set(names)
    for sub in ("new", "check", "convert", "form", "restyle", "ask", "show"):
        doc(sub, "-h")
    assert json.loads(doc("fill", "报价单")[1])
    code, out = doc("fill", "项目合同")
    rows = [re.split(r"\s{2,}", line.strip(), maxsplit=1) for line in out.splitlines() if line.strip()]
    assert code == 0 and {r[0] for r in rows} <= {"填", "选一项", "表单", "表格列"}
    (tmp_path / "v.json").write_text('{"项目名称": "滨江大楼"}')
    args = ("fill", "项目合同", tmp_path / "o.docx", "--values", tmp_path / "v.json")
    code, out = doc(*args)  # project 生成草稿要带 -y；没带时说明原因，不生成
    assert code == cli.NOT_RUN and "加 -y" in out and not (tmp_path / "o.docx").exists()
    assert doc(*args, "-y")[0] == 1 and (tmp_path / "o.docx").is_file()
    before = sorted(folder.iterdir())
    code, out = doc("use", "开工报告", folder.name)  # project 不带 -y：终端里由 doc 确认，这里只预览
    assert code == cli.NOT_RUN and "加 -y" in out and sorted(folder.iterdir()) == before
    assert doc("use", "开工报告", folder.name, "-y")[0] == 0 and len(sorted(folder.iterdir())) == len(before) + 1
    assert list((state / "doc").rglob("*")) and not (Path(env["HOME"]) / ".local/state/doc").exists()
    assert doc("quote", "new", "演练报价", "--item", "名称=料,单位=件,数量=1,进价=1", "-y")[0] == 0 and list(outputs.rglob("演练报价*.xlsx"))


def test_minutes_local_fill(tmp_path, run, js):
    from docx import Document

    data = js("fill", "会议纪要", "--example")
    assert len(data) == 9
    source = tmp_path / "值.json"
    source.write_text(json.dumps(data))
    out = tmp_path / "纪要.docx"
    run("fill", "会议纪要", out, "--values", source, "-n")
    assert not out.exists()
    run("fill", "会议纪要", out, "--values", source, "-y")
    cells = {c.text for t in Document(out).tables for r in t.rows for c in r.cells}
    assert set(data.values()) <= cells
    draft = tmp_path / "草稿.docx"
    msg = run("fill", "会议纪要", draft, "--set", "项目名称=滨江", "--set", "议题=调试", "-y", code=1)
    assert "还有 7 处没填" in msg and "会议时间" in msg and draft.exists()
    assert "调试" in {c.text for t in Document(draft).tables for r in t.rows for c in r.cells}
    for args in [("--set", "写错=测试"), ("--example",), ("--values", source, "--set", "议题=重复")]:
        run("fill", "会议纪要", tmp_path / "错.docx", *args, "-y", code=2)
        assert not (tmp_path / "错.docx").exists()


def test_quote_includes_tax_without_separate_tax_rows():
    from doc.engine.make_xlsx import make, to_bytes

    part = {"名称": "设备", "明细": [["主机", "", "", "台", 2, 113, ""]]}
    for item in (part, {**part, "税率": 0.13}):
        sheet = openpyxl.load_workbook(io.BytesIO(to_bytes(make("报价单", {"分项": [item]}))), data_only=True).active
        assert sheet["G5"].value == "单价（元，含税）"
        assert sheet["H9"].value == 226
        assert sheet["A10"].value == "人民币大写"
        assert sheet.max_row == 10
