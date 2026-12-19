"""把一份 JSON 填进 doc 的 Word 模板，或列出模板要填哪些空。

用法：uv run fill_docx.py 模板.dotx --list                     列出要填的空、选项和表格列
      uv run fill_docx.py 模板.dotx 输出.docx --values 值.json   填好另存（不覆盖已有文件）

值.json：{"合同名称": "…", "税率": "13%", "专用／普通": "专用", "表格": [["1", "…"], …]}
  键是【】里的提示、字段名，或表单的标签（项目名称、培训地点）；合同的同名字段处处一起更新。
  「表格」是清单行，一行一个列表，按表头顺序；多了自动加行，合同里用不到的空行删掉。
没给值的空原样留着并列出来，退出码 1；不认识的键报错，不写文件。"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import zipfile
from pathlib import Path

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
BLANK = re.compile(r"【([^【】]+)】")
TABLE = "表格"


def q(tag):
    return f"{{{W}}}{tag}"


def text(el):
    return "".join(t.text or "" for t in el.iter(q("t")))


def set_text(el, value):
    """Put `value` in the element's first run and empty the rest, keeping the run's format."""
    ts = list(el.iter(q("t")))
    if not ts:
        p = el if el.tag == q("p") else next(el.iter(q("p")))
        ts = [etree.SubElement(etree.SubElement(p, q("r")), q("t"))]
    ts[0].text = value
    ts[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for t in ts[1:]:
        t.text = ""


def style(el):
    s = el.find(".//w:pStyle", NS)
    return s.get(q("val")) if s is not None else ""


def cells(tr):
    return tr.findall("w:tc", NS)


def item_table(root):
    """(table, header row, item rows) of the list in a contract or form: the rows under the repeated header, down to
    the first row with fewer cells."""
    for tbl in root.iter(q("tbl")):
        rows = tbl.findall("w:tr", NS)
        for i, tr in enumerate(rows):
            if tr.find("w:trPr/w:tblHeader", NS) is not None:
                items = []
                for r in rows[i + 1:]:
                    if len(cells(r)) != len(cells(tr)):
                        break
                    items.append(r)
                return tbl, tr, items
    return None


def labels(root):
    """{label: blank cell} of a form: a label cell followed by its blank."""
    out = {}
    for tr in root.iter(q("tr")):
        row = cells(tr)
        if tr.find("w:trPr/w:tblHeader", NS) is not None:
            continue
        for a, b in zip(row, row[1:]):
            paras = a.findall("w:p", NS)
            if paras and style(a) == LABEL_STYLE.get("id") and style(b) != LABEL_STYLE.get("id"):
                out[text(paras[0]).strip()] = b
    return out


LABEL_STYLE: dict[str, str] = {}


class Template:
    def __init__(self, path: Path):
        with zipfile.ZipFile(path) as z:
            self.parts = {i.filename: z.read(i) for i in z.infolist()}
        self.xml = {n: etree.fromstring(b) for n, b in self.parts.items()
                    if re.fullmatch(r"word/(document|header\d*|footer\d*)\.xml", n)}
        self.body = self.xml["word/document.xml"]
        styles = etree.fromstring(self.parts["word/styles.xml"])
        LABEL_STYLE["id"] = next((s.get(q("styleId")) for s in styles.iter(q("style"))
                                  if s.find("w:name", NS).get(q("val")) == "表格标签"), None)

    def controls(self):
        for root in self.xml.values():
            for sdt in root.iter(q("sdt")):
                alias, tag = sdt.find("w:sdtPr/w:alias", NS), sdt.find("w:sdtPr/w:tag", NS)
                yield sdt, alias.get(q("val")) if alias is not None else "", tag.get(q("val")) if tag is not None else ""

    def blanks(self):
        """Names still to fill, in document order: controls showing a 【】, and other 【】 in plain text."""
        names = []
        for root in self.xml.values():
            for p in root.iter(q("p")):
                inside = [s for s in p.iter(q("sdt"))]
                for sdt in inside:
                    if BLANK.search(text(sdt)):
                        names.append(sdt.find("w:sdtPr/w:alias", NS).get(q("val")))
                plain = "".join(t.text or "" for t in p.iter(q("t")) if not any(True for _ in t.iterancestors(q("sdt"))))
                names += BLANK.findall(plain)
        return list(dict.fromkeys(names))

    def columns(self):
        found = item_table(self.body)
        return [text(c) for c in cells(found[1])] if found else []

    def keys(self):
        return set(self.blanks()) | {t for _, _, t in self.controls() if t} | set(labels(self.body)) \
            | ({TABLE} if self.columns() else set())

    def fill(self, values: dict):
        if unknown := [k for k in values if k not in self.keys()]:
            raise ValueError(f"模板里没有：{'、'.join(unknown)}（--list 看要填哪些）")
        rows = values.get(TABLE)
        if rows is not None:
            self.fill_rows(rows)
        bound = {}
        for sdt, alias, tag in self.controls():
            value = values.get(alias, values.get(tag) if tag else None)
            if value is not None:
                set_text(sdt.find("w:sdtContent", NS), str(value))
                if tag:
                    bound[tag] = str(value)
        for label, cell in labels(self.body).items():
            if label in values and label != TABLE:
                set_text(cell, str(values[label]))
        for root in self.xml.values():
            for t in root.iter(q("t")):
                if t.text and "【" in t.text:
                    t.text = BLANK.sub(lambda m: str(values.get(m[1], m[0])), t.text)
        if bound and "customXml/item1.xml" in self.parts:  # Word shows what the store holds, so it must agree
            store = etree.fromstring(self.parts["customXml/item1.xml"])
            for el in store:
                if (tag := etree.QName(el).localname) in bound:
                    el.text = bound[tag]
            self.parts["customXml/item1.xml"] = etree.tostring(store, xml_declaration=True, encoding="UTF-8", standalone=True)

    def fill_rows(self, rows):
        _, head, items = item_table(self.body)
        n = len(cells(head))
        for r in rows:
            if len(r) != n:
                raise ValueError(f"「表格」每行要有 {n} 列（{'、'.join(self.columns())}），这一行有 {len(r)} 列：{r}")
        while len(items) < len(rows):
            new = copy.deepcopy(items[-1])
            items[-1].addnext(new)
            items.append(new)
        numbered = style(cells(items[0])[0]) == "TableIndex"  # a contract numbers its rows itself
        for tr, row in zip(items, rows):
            for i, (c, v) in enumerate(zip(cells(tr), row)):
                if not (i == 0 and numbered):
                    set_text(c, str(v))
        if numbered:
            for tr in items[len(rows):]:
                tr.getparent().remove(tr)

    def save(self, out: Path):
        for name, root in self.xml.items():
            self.parts[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        if out.suffix.lower() == ".docx":
            self.parts["[Content_Types].xml"] = self.parts["[Content_Types].xml"].replace(
                b"wordprocessingml.template.main+xml", b"wordprocessingml.document.main+xml")
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED) as z:
            for name, data in self.parts.items():
                z.writestr(name, data)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("template", type=Path)
    p.add_argument("out", type=Path, nargs="?")
    p.add_argument("--values", type=Path)
    p.add_argument("--list", action="store_true")
    a = p.parse_args(argv)
    t = Template(a.template)
    if a.list:
        for name in t.blanks():
            print(("选一项  " if "／" in name else "填      ") + name)
        for name in labels(t.body):
            print("表单    " + name)
        if t.columns():
            print("表格列  " + "、".join(t.columns()))
        return 0
    if not a.out or not a.values:
        p.error("要写输出文件和 --values")
    if a.out.exists():
        print(f"已经有 {a.out}，没写", file=sys.stderr)
        return 2
    try:
        t.fill(json.loads(a.values.read_text(encoding="utf-8")))
    except ValueError as e:
        print(f"没写：{e}", file=sys.stderr)
        return 2
    t.save(a.out)
    print(a.out)
    left = t.blanks()
    if left:
        print(f"还有 {len(left)} 处没填：" + "、".join(left))
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
