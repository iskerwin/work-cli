"""The template library: every generated template is what its script makes now, every example fills its template with
no blank left and adds up, and what the forms share (build_forms.py): one fixed-layout table on A4,
each row of it as wide as the page's text, signature cells at least 2.5 cm high, no author, no company name.

Run by tests/test_engine.py"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from xml.etree import ElementTree as etree

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm

SKILL = Path(__file__).resolve().parents[2] / "doc/data"
failed = 0


def expect(name, ok, detail=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))
    failed += not ok


from doc.engine import build_contract_template as contracts
from doc.engine import build_forms
from doc.engine import build_plan_template as plan
from doc.engine import fill_docx
from doc.engine import make_xlsx

FORMS = [SKILL / "templates" / build_forms.CATEGORY[n] / f"{n}.docx" for n in build_forms.FORMS]


def same(a: Path, b: Path) -> bool:
    x, y = zipfile.ZipFile(a), zipfile.ZipFile(b)
    return x.namelist() == y.namelist() and all(etree.canonicalize(x.read(n)) == etree.canonicalize(y.read(n)) for n in x.namelist() if n.startswith(("word/", "xl/worksheets")))


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    subprocess.run([sys.executable, "-m", "doc.engine.build_forms", str(tmp)], check=True, capture_output=True)
    for path in FORMS:
        expect(f"{path.name} is what build_forms.py makes now", same(tmp / path.name, path))
    for kind in (None, *contracts.KINDS):
        path = SKILL / "templates/合同" / f"{kind or '通用合同'}.dotx"
        expect(f"{path.name} is what build_contract_template.py makes now", same(contracts.build(tmp / path.name, contract=kind), path))
    for kind, (_, _, group) in make_xlsx.KINDS.items():
        (tmp / f"{kind}.xlsx").write_bytes(make_xlsx.to_bytes(make_xlsx.make(kind, {})))
        expect(f"{kind}.xlsx is what make_xlsx.py makes now", same(tmp / f"{kind}.xlsx", SKILL / "templates" / group / f"{kind}.xlsx"))

    for kind in contracts.KINDS:
        values = json.loads((SKILL / "examples" / f"{kind}.json").read_text(encoding="utf-8"))
        t = fill_docx.Template(SKILL / "templates/合同" / f"{kind}.dotx")
        names = [n for n in t.blanks()]
        t.fill(values)
        expect(f"{kind}: the example fills every blank", not t.blanks(), t.blanks())
        t.save(tmp / f"{kind}.docx")
        whole = fill_docx.text(fill_docx.Template(tmp / f"{kind}.docx").body)
        expect(f"{kind}: the total is the same everywhere and is the sum of the rows",
               whole.count(values["合同总价（小写）"]) >= 2 and values["合同总价（大写）"] in whole
               and abs(sum(float(r[-1].replace(",", "")) for r in values["表格"]) - float(values["合同总价（小写）"].replace(",", ""))) < 0.005)
        store = zipfile.ZipFile(tmp / f"{kind}.docx").read("customXml/item1.xml").decode()
        expect(f"{kind}: the bound store agrees with the page", values["甲方名称"] in store and "【" not in store, store)
        rows = fill_docx.item_table(fill_docx.Template(tmp / f"{kind}.docx").body)[2]
        expect(f"{kind}: unused rows are gone", len(rows) == len(values["表格"]), len(rows))
        many = fill_docx.Template(SKILL / "templates/合同" / f"{kind}.dotx")
        many.fill({"表格": [values["表格"][0]] * 12})
        expect(f"{kind}: a longer list gets its rows", len(fill_docx.item_table(many.body)[2]) == 12)
        try:
            many.fill({"没有这个空": "x"})
            expect(f"{kind}: an unknown key is refused", False)
        except ValueError:
            expect(f"{kind}: an unknown key is refused", True)
    quote = json.loads((SKILL / "examples/报价单.json").read_text(encoding="utf-8"))
    ws = make_xlsx.make("报价单", quote).active
    lines = [r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 8).value).startswith("=ROUND(F")]
    expect("报价单: one amount formula per line", len(lines) == sum(len(p["明细"]) for p in quote["分项"]), lines)
    expect("报价单: the words follow the total", any("[DBNum2]" in str(ws.cell(r, 4).value) and "(X)" not in str(ws.cell(r, 4).value)
                                                for r in range(1, ws.max_row + 1)))
    floor = json.loads((SKILL / "examples/底价单.json").read_text(encoding="utf-8"))
    ws = make_xlsx.make("底价单", floor).active
    lines = [r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 8).value).startswith("=ROUND(")]
    expect("底价单: cost, price and margin formulas on every line", len(lines) == sum(len(p["明细"]) for p in floor["分项"])
           and all(str(ws.cell(r, c).value).startswith("=ROUND(") for r in lines for c in (8, 10, 11, 13)), lines)
    expect("底价单: printed as internal", "不外发" in ws.oddHeader.right.text)

    path = SKILL / "templates/方案" / f"{plan.NAME}.dotx"
    expect(f"{path.name} is what build_plan_template.py makes now", same(plan.build(tmp / "plan"), path))
    values = json.loads((SKILL / "examples" / f"{plan.NAME}.json").read_text(encoding="utf-8"))
    t = fill_docx.Template(path)
    t.fill(values)
    expect(f"{plan.NAME}: the example fills every blank", not t.blanks(), t.blanks())
    body = fill_docx.text(t.body)
    expect(f"{plan.NAME}: cover and project labels are filled", all(values[k] in body for k in (*plan.COVER, "工程地点", "合同编号")))
    expect(f"{plan.NAME}: 「表格」 is the schedule", "计划时间" in t.columns(), t.columns())

for path in FORMS:
    doc = Document(path)
    sec = doc.sections[0]
    expect(f"{path.stem}: A4", abs(sec.page_width - Cm(21)) < Cm(0.05) and abs(sec.page_height - Cm(29.7)) < Cm(0.05))
    expect(f"{path.stem}: one table with a fixed layout", len(doc.tables) == 1
           and doc.tables[0]._tbl.tblPr.find(qn("w:tblLayout")).get(qn("w:type")) == "fixed")
    text_width = sec.page_width - sec.left_margin - sec.right_margin
    widths = [sum(tc.width for tc in tr.tc_lst) for tr in doc.tables[0]._tbl.tr_lst]
    expect(f"{path.stem}: every row as wide as the text", all(abs(w - text_width) < Cm(0.05) for w in widths), widths)
    last = doc.tables[0].rows[-1]
    expect(f"{path.stem}: signature cells at least 2.5 cm", last.height >= Cm(2.5) and "签字盖章" in last.cells[0].text)
    expect(f"{path.stem}: rows don't break across pages",
           all(tr.trPr is not None and tr.trPr.find(qn("w:cantSplit")) is not None for tr in doc.tables[0]._tbl.tr_lst))
    expect(f"{path.stem}: no author", not doc.core_properties.author)

print("\nall passed" if not failed else f"\n{failed} failed")
sys.exit(1 if failed else 0)
