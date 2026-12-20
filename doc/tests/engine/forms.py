"""xlsx_form_to_docx.py 的回归测试。由 tests/test_engine.py 运行"""
import subprocess, sys, tempfile
from pathlib import Path
import openpyxl
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.properties import PageSetupProperties
from docx import Document
from docx.oxml.ns import qn

SCRIPT = "doc.engine.xlsx_form_to_docx"
fails = []


def expect(name, ok, detail=""):
    print(("ok  " if ok else "FAIL"), name)
    if not ok:
        fails.append(name)
        print(detail)


def form(path, parties, notes):
    """序号 header with a 2x2 merge, grouped rows, a grouped <col> range, optional notes, a k-party signature block."""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "验收单"
    ws["A1"] = "设备验收清单"; ws["A1"].font = Font(name="仿宋", size=14, bold=True); ws.merge_cells("A1:J2")
    for col, t in zip("ABCD", ["序号", "产品系列", "产品名称", "规格"]):
        ws[f"{col}3"] = t; ws.merge_cells(f"{col}3:{col}4")
    ws["E3"] = "合同条款"; ws.merge_cells("E3:F4")
    ws["G3"] = "验收结果"; ws.merge_cells("G3:J3")
    for col, t in zip("GHIJ", ["合格", "不合格", "说明", "资料"]):
        ws[f"{col}4"] = t
    for r in range(5, 9):
        ws[f"A{r}"] = "=ROW()-4"
        ws[f"C{r}"] = f"设备{r}"
        ws[f"D{r}"] = "第一行\n第二行"
        ws[f"E{r}"] = "1.2"; ws.merge_cells(f"E{r}:F{r}")
    ws["B5"] = "核心"; ws.merge_cells("B5:B7"); ws["B8"] = "配套"
    r = 9
    if notes:
        ws[f"A{r}"] = "结论"; ws.merge_cells(f"A{r}:J{r}")
        ws.merge_cells(f"A{r+1}:J{r+1}"); ws.row_dimensions[r + 1].height = 40   # empty writing row
        r += 2
    bounds = {3: ["A:C", "D:F", "G:J"], 2: ["A:E", "F:J"]}[parties]
    for i, span in enumerate(bounds):
        a, b = span.split(":")
        ws[f"{a}{r}"] = f"单位{i + 1}"; ws.merge_cells(f"{a}{r}:{b}{r}")
        ws[f"{a}{r+1}"] = "项目负责人（签字）\n年　月　日"; ws.merge_cells(f"{a}{r+1}:{b}{r+1}")
        ws[f"{a}{r+1}"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    for c in "ABCDEFGHIJ":
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None and cell.coordinate != "A1":
                    cell.font = Font(name="仿宋", size=10, bold=cell.row in (3, 4))
    ws.column_dimensions.group("G", "H", hidden=False)   # one <col min max> for G:H
    ws.column_dimensions["G"].width = 5
    ws.column_dimensions["D"].width = 30
    ws.print_area = f"A1:J{r + 1}"
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.fitToHeight = 1
    wb.save(path)
    return r


def convert(src, dst):
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(dst)], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def cell_texts(tr):
    return ["\n".join("".join(t.text or "" for t in p.iter(qn("w:t"))) for p in tc.findall(qn("w:p")))
            for tc in tr.findall(qn("w:tc"))]


def width(tc):
    return int(tc.find(qn("w:tcPr")).find(qn("w:tcW")).get(qn("w:w")))


with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    for parties, notes in ((3, False), (2, True)):
        src, dst = d / f"f{parties}.xlsx", d / f"f{parties}.docx"
        sign_row = form(src, parties, notes)
        code, out = convert(src, dst)
        expect(f"{parties} parties: converts", code == 0, out)
        if code:
            continue
        doc = Document(dst)
        tbls = doc.element.body.findall(qn("w:tbl"))
        expect(f"{parties} parties: one table", len(tbls) == 1, len(tbls))
        trs = tbls[0].findall(qn("w:tr"))
        expect(f"{parties} parties: title paragraph", doc.paragraphs[0].text == "设备验收清单", doc.paragraphs[0].text)
        expect(f"{parties} parties: header rows repeat",
               all(tr.find(qn("w:trPr")).find(qn("w:tblHeader")) is not None for tr in trs[:2])
               and trs[2].find(qn("w:trPr")).find(qn("w:tblHeader")) is None)
        nums = [cell_texts(tr)[0] for tr in trs[2:6]]
        expect(f"{parties} parties: ROW() numbering becomes 1-4", nums == ["1", "2", "3", "4"], nums)
        expect(f"{parties} parties: multi-line text kept", "第一行\n第二行" in cell_texts(trs[2]), cell_texts(trs[2]))
        sign = trs[-1].findall(qn("w:tc"))
        ws_ = [width(tc) for tc in sign]
        expect(f"{parties} parties: {parties} equal signature cells",
               len(sign) == parties and max(ws_) - min(ws_) <= 2, ws_)
        expect(f"{parties} parties: date line verbatim with U+3000",
               all(t.endswith("年　月　日") for t in cell_texts(trs[-1])), cell_texts(trs[-1]))
        h = int(trs[-1].find(qn("w:trPr")).find(qn("w:trHeight")).get(qn("w:val")))
        expect(f"{parties} parties: signature row >= 2.5 cm", h >= 71 * 20, h)
        expect(f"{parties} parties: no row splits", all(tr.find(qn("w:trPr")).find(qn("w:cantSplit")) is not None for tr in trs))
        vm = [tc for tr in trs for tc in tr.findall(qn("w:tc")) if tc.find(qn("w:tcPr")).find(qn("w:vMerge")) is not None]
        expect(f"{parties} parties: vertical merges kept", len(vm) >= 4 + 3, len(vm))
        grid = sum(int(g.get(qn("w:w"))) for g in tbls[0].find(qn("w:tblGrid")))
        row_w = [sum(width(tc) for tc in tr.findall(qn("w:tc"))) for tr in trs]
        expect(f"{parties} parties: every row spans the grid", all(abs(w - grid) <= 12 for w in row_w), (grid, row_w))
        if notes:
            empty = [tr for tr in trs if cell_texts(tr) == [""] and len(tr.findall(qn("w:tc"))) == 1]
            hh = [int(tr.find(qn("w:trPr")).find(qn("w:trHeight")).get(qn("w:val"))) for tr in empty]
            expect("notes: empty writing row keeps its height", hh == [800], hh)
        # 符合/不合格 floor: G and H come from one grouped <col> and must not be squeezed below a one-line label
        hdr = trs[1].findall(qn("w:tc"))
        lab = {cell_texts_tr: width(tc) for tc, cell_texts_tr in zip(hdr, cell_texts(trs[1]))}
        need = int((3 * 10 * 2.54 / 72 + 0.38) / 2.54 * 1440)
        expect(f"{parties} parties: 不合格 fits on one line", lab.get("不合格", 0) >= need, (lab, need))

def plain_list(path):
    """A plain item list: title, one-row header, grouped rows, a price column to leave out, no signature."""
    wb = openpyxl.Workbook(); ws = wb.active
    ws["A1"] = "设备材料清单"; ws["A1"].font = Font(name="仿宋", size=14, bold=True); ws.merge_cells("A1:F1")
    for col, t in zip("ABCDEF", ["序号", "产品系列", "产品名称", "数量", "单价", "备注"]):
        ws[f"{col}2"] = t; ws[f"{col}2"].font = Font(name="仿宋", size=10, bold=True)
    for r in range(3, 6):
        ws[f"A{r}"] = "=ROW()-2"; ws[f"C{r}"] = f"设备{r}"; ws[f"D{r}"] = r; ws[f"E{r}"] = 100
    ws["B3"] = "核心"; ws.merge_cells("B3:B4")
    ws.column_dimensions["C"].width = 30
    wb.save(path)


def table_rows(path):
    return Document(path).element.body.find(qn("w:tbl")).findall(qn("w:tr"))


with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    src = d / "list.xlsx"
    plain_list(src)

    dst = d / "equip.docx"
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(dst), "--acceptance", "设备", "--columns", "A:D"],
                       capture_output=True, text=True)
    expect("acceptance equipment: converts", p.returncode == 0, p.stdout + p.stderr)
    if p.returncode == 0:
        doc = Document(dst)
        expect("acceptance: 验收 added to the title", doc.paragraphs[0].text == "设备材料验收清单", doc.paragraphs[0].text)
        trs = table_rows(dst)
        h1, h2 = cell_texts(trs[0]), cell_texts(trs[1])
        expect("acceptance equipment: group headers", h1[-3:] == ["施工单位调试记录", "检测、验收结果", "文件资料"], h1)
        expect("acceptance equipment: check columns", h2[-7:-1] == ["符合", "不符合", "说明", "合格", "不合格", "说明"], h2)
        expect("acceptance: --columns leaves out 单价", "单价" not in h1 + h2, h1 + h2)
        expect("acceptance: one-row header stretched over both rows",
               trs[1].findall(qn("w:tc"))[0].find(qn("w:tcPr")).find(qn("w:vMerge")) is not None)
        expect("acceptance: items and numbering kept", [cell_texts(tr)[0] for tr in trs[2:5]] == ["1", "2", "3"],
               [cell_texts(tr)[0] for tr in trs[2:5]])
        sign = cell_texts(trs[-2])
        expect("acceptance equipment: three parties", sign == ["建设单位", "施工单位", "检测、验收单位"], sign)
        ws_ = [width(tc) for tc in trs[-1].findall(qn("w:tc"))]
        expect("acceptance: equal signature cells", max(ws_) - min(ws_) <= 2, ws_)

    dst = d / "soft.docx"
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(dst), "--acceptance", "software",
                        "--columns", "A:D", "--parties", "甲方，乙方，监理", "--title", "平台验收单"],
                       capture_output=True, text=True)
    expect("acceptance software: converts", p.returncode == 0, p.stdout + p.stderr)
    if p.returncode == 0:
        doc = Document(dst)
        expect("acceptance: --title used as is", doc.paragraphs[0].text == "平台验收单", doc.paragraphs[0].text)
        trs = table_rows(dst)
        expect("acceptance software: group headers", cell_texts(trs[0])[-3:] == ["乙方调试记录", "甲方验收结果", "交付资料"],
               cell_texts(trs[0]))
        texts = [cell_texts(tr) for tr in trs]
        expect("acceptance software: conclusion row and an empty row to write in",
               ["整体验收结论及待整改事项"] in texts and texts[texts.index(["整体验收结论及待整改事项"]) + 1] == [""], texts[-5:])
        expect("acceptance: --parties replaces the template's", cell_texts(trs[-2]) == ["甲方", "乙方", "监理"], cell_texts(trs[-2]))

    dst = d / "picked.docx"
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(dst), "--acceptance", "equipment",
                        "--columns", "a,C:D,F"], capture_output=True, text=True)
    expect("--columns picks separate columns: converts", p.returncode == 0, p.stdout + p.stderr)
    if p.returncode == 0:
        trs = table_rows(dst)
        expect("--columns a,C:D,F: only those columns, in sheet order",
               cell_texts(trs[0])[:4] == ["序号", "产品名称", "数量", "备注"], cell_texts(trs[0]))
        expect("--columns: numbering and values follow their rows", cell_texts(trs[2])[:3] == ["1", "设备3", "3"],
               cell_texts(trs[2]))
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(d / "x.docx"), "--columns", "A;B"],
                       capture_output=True, text=True)
    expect("--columns with a bad letter is refused", p.returncode != 0 and "Traceback" not in p.stderr, p.stderr)

    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(d / "x.docx"), "--parties", "甲,乙"],
                       capture_output=True, text=True)
    expect("--parties without --acceptance is refused", p.returncode == 2, p.stdout + p.stderr)
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(src), str(d / "no-such-dir" / "x.docx")],
                       capture_output=True, text=True)
    expect("missing output folder is reported, not a traceback", p.returncode == 2 and "Traceback" not in p.stderr, p.stderr)

    # totals at the foot of a list (总计, 其中：…, 税额) are left out; a section row stays
    wb = openpyxl.Workbook(); ws = wb.active
    for col, t in zip("ABCDE", ["序号", "产品名称", "数量", "单价", "合价"]):
        ws[f"{col}1"] = t
    ws["A2"] = "消防设备安装费用"; ws.merge_cells("A2:E2")
    for i, r in enumerate((3, 4), 1):
        ws[f"A{r}"] = i; ws[f"B{r}"] = f"设备{i}"; ws[f"C{r}"] = 1; ws[f"D{r}"] = 10; ws[f"E{r}"] = 10
    for r, t in ((5, "总计"), (6, "其中：设备费（第 1 至 2 项）"), (7, "其中：税额合计")):
        ws[f"A{r}"] = t; ws.merge_cells(f"A{r}:D{r}"); ws[f"E{r}"] = 20
    wb.save(d / "totals.xlsx")
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(d / "totals.xlsx"), str(d / "totals.docx"),
                        "--acceptance", "设备", "--columns", "A:C"], capture_output=True, text=True)
    expect("acceptance with totals: converts", p.returncode == 0, p.stdout + p.stderr)
    if p.returncode == 0:
        firsts = [cell_texts(tr)[0] for tr in table_rows(d / "totals.docx")]
        expect("acceptance: total rows left out, section row kept",
               "消防设备安装费用" in firsts and not any(t.startswith(("总计", "其中")) for t in firsts), firsts)
        expect("acceptance: leaving out totals is reported", "left out 3 total rows" in p.stdout, p.stdout)

    # the title survives a print area that starts right of its merge, or below the 顶端标题行
    for case, setup in (("print area starts right of the title merge", lambda ws: setattr(ws, "print_area", "B1:F5")),
                        ("print area starts below the print title rows",
                         lambda ws: (setattr(ws, "print_area", "A3:F5"), setattr(ws, "print_title_rows", "1:2")))):
        wb = openpyxl.Workbook(); ws = wb.active
        ws["A1"] = "XX项目设备验收单"; ws.merge_cells("A1:F1")
        for i, h in enumerate(["序号", "名称", "型号", "单位", "数量", "备注"], 1):
            ws.cell(3, i, h)
        for r in (4, 5):
            ws.cell(r, 1, r - 3); ws.cell(r, 2, "设备"); ws.cell(r, 4, "台"); ws.cell(r, 5, 1)
        setup(ws); wb.save(d / "t.xlsx")
        p = subprocess.run([sys.executable, "-m", SCRIPT, str(d / "t.xlsx"), str(d / "t.docx")], capture_output=True, text=True)
        expect(f"title kept: {case}", p.returncode == 0 and Document(d / "t.docx").paragraphs[0].text == "XX项目设备验收单",
               p.stdout + p.stderr)

    # without a print area, empty formatted columns right of the form are not part of it
    wb = openpyxl.Workbook(); ws = wb.active
    ws["A1"] = "设备验收清单"; ws.merge_cells("A1:C1")
    for i, h in enumerate(["序号", "名称", "数量"], 1):
        ws.cell(2, i, h)
    ws.append([1, "主机", 1]); ws["E3"].font = Font(bold=True)   # formatting only, so E is in the used range
    wb.save(d / "wide.xlsx")
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(d / "wide.xlsx"), str(d / "wide.docx")], capture_output=True, text=True)
    expect("no print area: empty columns right of the form are dropped",
           p.returncode == 0 and len(cell_texts(table_rows(d / "wide.docx")[0])) == 3, p.stdout + p.stderr)

    # a list with no title row is titled from its file name; a plain list without --acceptance gets a note
    named = d / "黄埔海关采购清单_20261116.xlsx"
    named.write_bytes((d / "totals.xlsx").read_bytes())
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(named), str(d / "n.docx"), "--acceptance", "设备"],
                       capture_output=True, text=True)
    expect("no title row: titled from the file name", p.returncode == 0 and
           Document(d / "n.docx").paragraphs[0].text == "黄埔海关设备验收清单", p.stdout + p.stderr)
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(named), str(d / "n2.docx")], capture_output=True, text=True)
    expect("plain list without --acceptance: converted, with a note", p.returncode == 0 and "--acceptance" in p.stderr,
           p.stdout + p.stderr)

    # --columns by header name, including another name for the same field
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(named), str(d / "c.docx"), "--acceptance", "设备",
                        "--columns", "序号,名称,数量"], capture_output=True, text=True)
    expect("--columns by name: converts", p.returncode == 0, p.stdout + p.stderr)
    if p.returncode == 0:
        expect("--columns 名称 finds 产品名称", cell_texts(table_rows(d / "c.docx")[0])[:3] == ["序号", "产品名称", "数量"],
               cell_texts(table_rows(d / "c.docx")[0]))
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(named), str(d / "c2.docx"), "--acceptance", "设备",
                        "--columns", "序号,规格"], capture_output=True, text=True)
    expect("--columns with a name the header lacks is refused and lists the header",
           p.returncode != 0 and "产品名称" in p.stderr and "Traceback" not in p.stderr, p.stderr)

    # --template fills a Word form: header, check columns and signature block stay; items, section row and title change
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(named), str(d / "tpl.docx"), "--template", str(d / "equip.docx")],
                       capture_output=True, text=True)
    expect("--template: fills", p.returncode == 0, p.stdout + p.stderr)
    if p.returncode == 0:
        doc = Document(d / "tpl.docx")
        trs = table_rows(d / "tpl.docx")
        texts = [cell_texts(tr) for tr in trs]
        expect("--template: title from the file name", doc.paragraphs[0].text == "黄埔海关设备验收清单", doc.paragraphs[0].text)
        expect("--template: header kept", texts[0][-3:] == ["施工单位调试记录", "检测、验收结果", "文件资料"], texts[0])
        expect("--template: section row is one merged cell", ["消防设备安装费用"] in texts, texts)
        items = [t for t in texts if t and t[0].isdigit()]
        expect("--template: the list's items, renumbered from 1, totals left out",
               [(t[0], t[2]) for t in items] == [("1", "设备1"), ("2", "设备2")], items)
        expect("--template: a template column the list lacks (产品系列) stays empty", all(t[1] == "" for t in items), items)
        expect("--template: the missing column is reported", "产品系列" in p.stdout, p.stdout)
        expect("--template: signature block kept", texts[-2] == ["建设单位", "施工单位", "检测、验收单位"], texts[-2:])
    p = subprocess.run([sys.executable, "-m", SCRIPT, str(named), str(d / "x.docx"), "--template", str(d / "equip.docx"),
                        "--columns", "A:C"], capture_output=True, text=True)
    expect("--template with --columns is refused", p.returncode == 2, p.stdout + p.stderr)

    # no output path: the form goes next to the list, and an existing file there is left alone
    run = lambda *a: subprocess.run([sys.executable, "-m", SCRIPT, str(src), *a], capture_output=True, text=True)
    p = run("--acceptance", "equipment")
    expect("no output path: written next to the list as list_验收单.docx",
           p.returncode == 0 and (d / "list_验收单.docx").is_file(), p.stdout + p.stderr)
    p = run("--acceptance", "equipment")
    expect("no output path: an existing file is not replaced", p.returncode == 2 and "already exists" in p.stderr,
           p.stdout + p.stderr)
    p = run()
    expect("no output path, no --acceptance: list.docx", p.returncode == 0 and (d / "list.docx").is_file(),
           p.stdout + p.stderr)

sys.exit(1 if fails else 0)
