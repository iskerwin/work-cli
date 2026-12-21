"""原件只读。明细交给报价导入器，条款按来源逐条保留原文。"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path

from . import DocError, importer, money

INFO = ("项目名称", "合同编号", "合同名称", "甲方", "乙方", "项目地点", "交货地点", "建设单位", "施工单位")
TOPICS = {"培训": r"培训|教学|操作指导", "交付": r"交付|移交|合格证|竣工资料|说明书",
          "验收": r"验收|调试|联动|检测|安装|测试|试运行|接入|开通|检查|交验"}
TARGETS = {"信息": "查看合同编号、单位和项目名称", "清单": "提取明细和原始位置",
           "验收": "提取验收、培训和交付条款", "交付": "提取交付要求", "培训": "提取培训要求"}


@dataclass
class Source:
    信息: dict = field(default_factory=dict)
    明细: list[dict] = field(default_factory=list)
    条款: list[dict] = field(default_factory=list)
    异常: list[str] = field(default_factory=list)
    冲突: list[str] = field(default_factory=list)
    映射: list[str] = field(default_factory=list)

    def scan(self, where, text):
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            for m in re.finditer(r"(项目名称|合同编号|合同名称|甲方|乙方|项目地点|交货地点|建设单位|施工单位)(?:[（(][^）)]{1,15}[）)])?\s*[：:]\s*(.+?)(?=\s+(?:甲方|乙方|合同编号|项目名称)[：:]|[；;]|$)", line):
                k, val = m[1], m[2].strip()
                if "【" in val or len(val) > 90:
                    continue
                if k in self.信息 and self.信息[k]["值"] != val:
                    self.冲突.append(f"{k} 不一致，核对 {self.信息[k]['来源']} 和 {where}")
                    continue
                self.信息[k] = {"值": val, "来源": where}
            tags = [k for k, rx in TOPICS.items() if re.search(rx, line)]
            if tags and len(line) >= 4:
                self.条款.append({"类型": tags, "原文": line, "来源": where})

    def merge(self, got, where, seen):
        self.异常.extend(got.notes)
        if got.check:
            self.异常.append(f"{where} 按版面或 OCR 识别，须核对原件")
        # 同一清单内允许相同物品分行，只有跨表才检查重叠。
        previous = dict(seen)
        for row in got.rows:
            key = tuple(row.get(k, "") for k in ("名称", "品牌", "规格型号", "单位"))
            if key in previous:
                old = previous[key]
                if all(row.get(k, "") == old.get(k, "") for k in ("数量", "单价", "分项", "备注")):
                    self.异常.append(f"{row['来源']} 与 {old['来源']} 内容重复，未重复计入，请核对")
                    continue
                self.冲突.append(f"{row['名称']} 在 {old['来源']} 和 {row['来源']} 有差异，请指定唯一清单")
            seen[key] = row
            self.明细.append(row)

    def select(self, kind):
        if kind == "信息":
            return [{"字段": k, **v} for k, v in self.信息.items()]
        if kind == "清单":
            return self.明细
        return [r for r in self.条款 if kind == "验收" or kind in r["类型"]]


def read(files, sheet="", mapping=None, pricing=False):
    from docx.opc.exceptions import PackageNotFoundError
    from pypdf.errors import PyPdfError
    from lxml.etree import XMLSyntaxError
    from zipfile import BadZipFile
    try:
        return _read(files, sheet, mapping, pricing)
    except (PackageNotFoundError, PyPdfError, XMLSyntaxError, BadZipFile, KeyError) as exc:
        raise DocError(f"无法读取文档，请检查格式、加密和文件完整性：{exc}") from exc


def _read(files, sheet, mapping, pricing):
    from .engine.legacy import modern
    src, seen = Source(), {}
    for path in files:
        if not path.is_file():
            raise DocError(f"没有 {path}")
        ext = path.suffix.lower()
        if ext in (".doc", ".xls"):
            path = modern(path)
            ext = path.suffix.lower()
        if ext == ".docx":
            from docx import Document
            doc = Document(path)
            for n, par in enumerate(doc.paragraphs, 1):
                src.scan(f"{path.name} 第 {n} 段", par.text)
            for i, table in enumerate(doc.tables, 1):
                where = f"{path.name} 表 {i}"
                grid = [[c.text for c in r.cells] for r in table.rows]
                got = importer.table(grid, where)
                if not got.rows:
                    for j, cells in enumerate(grid, 1):
                        vals = list(dict.fromkeys(k.strip() for k in cells if k.strip()))
                        if vals:
                            src.scan(f"{where} 第 {j} 行", ("：" if vals[0].rstrip("：:") in INFO else " ").join(vals))
                src.merge(got, where, seen)
        elif ext in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(path, data_only=True)
            raw = load_workbook(path)
            if sheet and sheet not in wb.sheetnames:
                raise DocError(f"找不到工作表 {sheet}，可选 {'、'.join(wb.sheetnames)}")
            used = []
            for ws in wb.worksheets:
                if sheet and ws.title != sheet:
                    continue
                if ws.sheet_state != "visible":
                    src.异常.append(f"忽略隐藏工作表 {ws.title}")
                    continue
                where = f"{path.name} {ws.title}"
                grid = []
                for n, row in enumerate(ws.iter_rows(values_only=True), 1):
                    if ws.row_dimensions[n].hidden:
                        src.异常.append(f"{where} 第 {n} 行已隐藏，未导入")
                        grid.append([])
                        continue
                    grid.append(list(row))
                for i, row in enumerate(grid[:30]):
                    labels = [str(x or "").strip() for x in row]
                    changed = labels.copy()
                    for field_name, original in (mapping or {}).items():
                        if original in labels:
                            if labels.count(original) != 1:
                                raise DocError(f"表头 {original} 重复，请先区分")
                            for col, key in importer.columns(labels).items():
                                if key == field_name:
                                    changed[col] = ""
                            changed[labels.index(original)] = field_name
                    cols = importer.columns(changed)
                    if not cols:
                        continue
                    for k, v in (mapping or {}).items():
                        if v not in labels or cols.get(labels.index(v)) != k:
                            raise DocError(f"{where} 无法映射 {k}={v}")
                    if pricing and not (mapping or {}).get("单价"):
                        prices = [v for v in labels if re.search(r"单价|价格|销售价|含税价|未税价|采购价|进价|底价|报价$", v)]
                        if len(prices) > 1 or any(re.search("未税|不含税", x) for x in prices):
                            raise DocError(f"请核实含税单价：{'、'.join(prices)}。用 --map 单价=原列名 指定含税列")
                    src.映射 += [f"{labels[j]} → {v}" for j, v in cols.items()]
                    grid[i] = changed
                    break
                got = importer.table(grid, where)
                if got.rows:
                    used.append(ws.title)
                    if any(c.data_type == "f" and ws[c.coordinate].value is None for row in raw[ws.title] for c in row):
                        src.异常.append(f"{where} 存在未计算的公式，请在 Excel 重算保存后复查")
                    src.merge(got, where, seen)
            if len(used) > 1:
                src.冲突.append(f"{path.name} 有多张清单 {'、'.join(used)}，请用 --sheet 指定")
        elif ext == ".pdf":
            from pypdf import PdfReader
            for n, page in enumerate(PdfReader(path).pages, 1):
                text = page.extract_text()
                if len(text.strip()) < 20:
                    src.异常.append(f"{path.name} 第 {n} 页文字不足，需核对扫描件")
                src.scan(f"{path.name} 第 {n} 页", text)
            got = importer._pdf(path)
            if not src.条款 and any("文字不足" in msg for msg in src.异常):
                from . import ocr
                for page in ocr.read(path):
                    for row in ocr.lines(page):
                        src.scan(f"{path.name} OCR 第 {page['page']} 页", "".join(x["s"] for x in row))
            src.merge(got, path.name, seen)
        else:
            src.merge(importer.read(path, sheet), path.name, seen)
    if mapping and not src.映射:
        raise DocError("--map 仅用于 Excel 清单，请检查表头")
    return src


def compare(left, right):
    def group(src):
        groups = defaultdict(list)
        for row in src.明细:
            groups[tuple(row.get(k, "") for k in ("名称", "品牌", "规格型号", "单位"))].append(row)
        return groups

    before, after = group(left), group(right)
    if not before or not after:
        raise DocError("两份文件都要有含名称、数量的明细表")
    out = []
    for key in sorted(before.keys() | after.keys()):
        a, b = before[key], after[key]
        def total(rows):
            if any(not r.get("数量") for r in rows):
                return None
            return sum((Decimal(r["数量"]) for r in rows), Decimal(0))
        x, y = total(a), total(b)
        status = ("待核" if None in (x, y) else "新增" if not a else "缺少" if not b else
                  "一致" if x == y else "差异")
        out.append(dict(zip(("名称", "品牌", "型号", "单位"), key)) | {
            "状态": status, "原数": str(x) if x is not None else "", "现数": str(y) if y is not None else "",
            "差额": str(y - x) if None not in (x, y) else "", "来源": "、".join(r["来源"] for r in a + b)})
    return out
