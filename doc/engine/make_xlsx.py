"""做 doc 的 Excel 文档：报价单、底价单、设备清单。行数按数据来，公式随行生成，不用在空表里插行。

用法：uv run make_xlsx.py 报价单 输出.xlsx --values 值.json     照 examples/报价单.json 的写法给数据
      uv run make_xlsx.py --templates                           重做 templates/ 里的空白模板

不覆盖已有文件。公式的结果同时算好存进文件，不用先打开 Excel 就能预览；金额只在行合计四舍五入到分。"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from io import BytesIO
from math import ceil
from pathlib import Path

from lxml import etree

from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

from .. import money

HERE = Path(__file__).resolve().parent
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
THIN, THICK = Side(style="thin"), Side(style="medium")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
MONEY = "#,##0.00"
FINE_MONEY = "#,##0.00######"  # 单价不取整，有几位显示几位
WORDS = ('=IF(ROUND(ABS(X)*100,0)=0,"零元整",IF(X<0,"负","")&IF(INT(ROUND(ABS(X)*100,0)/100)=0,"",TEXT(INT(ROUND(ABS(X)*100,0)/100),'
         '"[DBNum2]")&"元")&IF(MOD(INT(ROUND(ABS(X)*100,0)/10),10)=0,IF(AND(INT(ROUND(ABS(X)*100,0)/100)>0,MOD(ROUND(ABS(X)*100,0),10)>0),'
         '"零",""),TEXT(MOD(INT(ROUND(ABS(X)*100,0)/10),10),"[DBNum2]")&"角")&IF(MOD(ROUND(ABS(X)*100,0),10)=0,"整",'
         'TEXT(MOD(ROUND(ABS(X)*100,0),10),"[DBNum2]")&"分"))')


def words(cell: str) -> str:
    """人民币大写公式（references/excel.md），X 换成合计格；TEXT 里的 X 不动。"""
    return WORDS.replace("(X)", f"({cell})").replace("IF(X<", f"IF({cell}<")


LOOKS = {"商务简约": dict(font="微软雅黑", fill="F2F2F2", size=14), "正式规范": dict(font="宋体", fill=None, size=16), "技术方案": dict(font="微软雅黑", fill="DCE6F1", size=14)}


class Sheet:
    def __init__(self, title: str, widths: list[float], landscape=True, look="商务简约", wb=None):
        self.look = LOOKS[look]
        self.fill = PatternFill("solid", fgColor=self.look["fill"]) if self.look["fill"] else None
        self.wb = wb or Workbook()
        if wb is None:
            self.wb.cached = {}  # 工作表 → {单元格: 公式的结果}，save 时写进文件
            self.ws = self.wb.active
        else:
            self.ws = self.wb.create_sheet()
        self.ws.title = title[:31]
        self.cached = self.wb.cached.setdefault(self.ws.title, {})
        self.n = len(widths)
        for i, w in enumerate(widths, 1):
            self.ws.column_dimensions[L(i)].width = w
        s = self.ws
        s.page_setup.paperSize, s.page_setup.orientation = 9, "landscape" if landscape else "portrait"
        s.page_setup.fitToWidth, s.page_setup.fitToHeight = 1, 0
        s.sheet_properties.pageSetUpPr.fitToPage = True
        s.print_options.horizontalCentered = True
        s.page_margins.left = s.page_margins.right = 0.5
        s.page_margins.top = s.page_margins.bottom = 0.6
        s.oddFooter.center.text = "第 &P 页 共 &N 页"
        self.row = 0

    def put(self, col, value, *, bold=False, size=10, h="left", fill=None, box=True, fmt=None, to=None, v=None):
        """v：公式的结果。"""
        c = self.ws.cell(self.row, col, value)
        if v is not None:
            self.cached[c.coordinate] = v
        for i in range(col, (to or col) + 1):
            x = self.ws.cell(self.row, i)
            x.font = Font(name=self.look["font"], size=size, bold=bold)
            x.alignment = Alignment(horizontal=h, vertical="center", wrap_text=True)
            if box:
                x.border = BOX
            if fill:
                x.fill = fill
        if to and to > col:
            self.ws.merge_cells(start_row=self.row, start_column=col, end_row=self.row, end_column=to)
        if fmt:
            c.number_format = fmt
        return c.coordinate

    def next(self, height=20.0):
        self.row += 1
        self.ws.row_dimensions[self.row].height = height

    def title(self, text):
        self.next(34)
        self.put(1, text, bold=True, size=self.look["size"], h="center", box=False, to=self.n)

    def info(self, pairs, split):
        """标签和值，一行两组；split 是第二组标签所在的列。"""
        for i in range(0, len(pairs), 2):
            self.next()
            (a, va), (b, vb) = pairs[i], pairs[i + 1] if i + 1 < len(pairs) else ("", "")
            self.put(1, f"{a}：{va}", box=False, to=split - 1)
            self.put(split, f"{b}：{vb}" if b else "", box=False, to=self.n)

    def head(self, columns, height=26):
        self.next(height)
        for i, c in enumerate(columns, 1):
            self.put(i, c, bold=True, size=11, h="center", fill=self.fill)
        self.ws.print_title_rows = f"{self.row}:{self.row}"
        self.ws.freeze_panes = f"A{self.row + 1}"

    def fit(self, values, widths):
        """行高：每行 15 磅。10 磅微软雅黑的中文约占 1.7 个列宽单位，西文 0.85（按 Excel 的渲染量的）。"""
        lines = max([1] + [ceil(sum(1.7 if ord(c) > 255 else 0.85 for c in str(v or "")) / max(1, w - 1))
                           for v, w in zip(values, widths)])
        return max(20.0, lines * 15.0 + 6)


def to_bytes(wb: Workbook) -> bytes:
    """保存，并把算好的结果写进公式单元格。"""
    raw = BytesIO()
    wb.save(raw)
    paths = {ws.title: f"xl/worksheets/sheet{n}.xml" for n, ws in enumerate(wb.worksheets, 1)}
    cached = {paths[name]: cells for name, cells in getattr(wb, "cached", {}).items() if cells}
    out = BytesIO()
    with zipfile.ZipFile(raw) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item)
            if cells := cached.get(item.filename):
                root = etree.fromstring(data)
                for c in root.iter(f"{{{MAIN}}}c"):
                    if c.find(f"{{{MAIN}}}f") is None or c.get("r") not in cells:
                        continue
                    v = c.find(f"{{{MAIN}}}v")
                    v = etree.SubElement(c, f"{{{MAIN}}}v") if v is None else v
                    got = cells[c.get("r")]
                    v.text = got if isinstance(got, str) else f"{Decimal(got):f}"
                    c.attrib.pop("t", None)
                    if isinstance(got, str):
                        c.set("t", "str")
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            zout.writestr(item, data)
    return out.getvalue()


def number(x):
    return None if x in ("", None) else x


def dec(x) -> Decimal:
    """明细里的数，空的按 0（和 Excel 对空单元格的算法一样）。"""
    return money.num(x) or Decimal(0)


QUOTE = ["序号", "名称", "品牌", "规格型号", "单位", "数量", "单价（元，含税）", "合价（元，含税）", "备注"]
QUOTE_W = [6, 24, 11, 34, 7, 8, 17, 17, 18]
QUOTE_BLANK = {"标题": "报价单", "客户": "", "项目": "", "报价单位": "", "报价日期": "", "联系人": "", "有效期": "",
               "分项": [{"名称": "设备、材料", "税率": 0.13, "明细": [[""] * 7] * 3}, {"名称": "安装、调试", "税率": 0.09, "明细": [[""] * 7]},
                       {"名称": "软件、技术服务", "税率": 0.06, "明细": [[""] * 7]}],
               "说明": ["税率按实际开票填写；小规模纳税人按征收率填写。", "交货期：", "付款方式：", "质保期：", "不含："]}


def quote(v: dict) -> Workbook:
    s = Sheet("报价单", QUOTE_W)
    s.title(v["标题"])
    s.info([(k, v.get(k, "")) for k in ("客户", "报价单位", "项目", "联系人", "报价日期", "有效期")], 5)
    s.head(QUOTE)
    first = s.row + 1
    subtotals, grand = [], Decimal(0)
    for k, part in enumerate(v["分项"]):
        s.next()
        s.put(1, "一二三四五六七八九十"[k], bold=True, h="center")
        s.put(2, part["名称"], bold=True, to=s.n)
        start, part_sum = s.row + 1, Decimal(0)
        for i, item in enumerate(part["明细"], 1):
            if len(item) != 7:
                raise ValueError(f"报价明细每行 7 项（名称、品牌、规格型号、单位、数量、单价、备注），这一行 {len(item)} 项：{item}")
            name, brand, spec, unit, n, price, note = item
            s.next(s.fit([name, brand, spec, note], [QUOTE_W[1], QUOTE_W[2], QUOTE_W[3], QUOTE_W[8]]))
            r = s.row
            amount = money.cents(dec(n) * dec(price))
            part_sum += amount
            s.put(1, f"=N(A{r - 1})+1", h="center", v=i)
            s.put(2, name), s.put(3, brand, h="center"), s.put(4, spec), s.put(5, unit, h="center")
            s.put(6, number(n), h="right"), s.put(7, number(price), h="right", fmt=FINE_MONEY)
            s.put(8, f"=ROUND(F{r}*G{r},2)", h="right", fmt=MONEY, v=amount), s.put(9, note)
        s.next()
        s.put(1, "小计", bold=True, h="right", to=7)
        subtotals.append((part["名称"], part["税率"], s.put(8, f"=SUBTOTAL(9,H{start}:H{s.row - 1})", bold=True, h="right", fmt=MONEY, v=part_sum), part_sum))
        grand += part_sum
        s.put(9, "")
    last = s.row
    s.next(26)
    s.put(1, "价税合计", bold=True, h="right", to=7)
    total = s.put(8, f"=SUBTOTAL(9,H{first}:H{last})", bold=True, h="right", fmt=MONEY, v=grand)
    s.put(9, "")
    for i in range(1, s.n + 1):
        s.ws.cell(s.row, i).border = Border(left=THIN, right=THIN, bottom=THIN, top=THICK)
    s.next()
    s.put(1, "人民币大写", bold=True, h="right", to=3)
    s.put(4, words(total), bold=True, to=s.n, v=money.words(grand))
    for name, rate, sub, value in subtotals:
        s.next()
        s.put(1, f"其中增值税：{name}", h="right", to=6)
        at = s.put(7, rate, h="right", fmt="0%")
        s.put(8, f"=ROUND({sub}/(1+{at})*{at},2)", h="right", fmt=MONEY, v=money.cents(value / (1 + dec(rate)) * dec(rate)))
        s.put(9, "")
    if v["说明"]:  # one cell, so a page break never splits it
        lines = ["说明", *(f"{i}. {line}" for i, line in enumerate(v["说明"], 1))]
        s.next(min(409.0, sum(s.fit([line], [sum(QUOTE_W)]) - 4 for line in lines) + 6))
        s.put(1, "\n".join(lines), box=False, to=s.n)
    return s.wb


LIST = ["序号", "设备名称", "品牌", "规格型号", "技术参数", "单位", "数量", "安装位置", "备注"]
LIST_W = [6, 22, 11, 20, 50, 7, 8, 18, 16]
LIST_BLANK = {"标题": "设备清单", "项目名称": "", "合同编号": "", "编制单位": "", "编制日期": "", "明细": [[""] * 8] * 15}


def equipment(v: dict) -> Workbook:
    s = Sheet("设备清单", LIST_W)
    s.title(v["标题"])
    s.info([(k, v.get(k, "")) for k in ("项目名称", "合同编号", "编制单位", "编制日期")], 5)
    s.head(LIST)
    above = s.row
    for n, item in enumerate(v["明细"], 1):
        if len(item) != 8:
            raise ValueError(f"设备清单每行 8 项（{'、'.join(LIST[1:])}），这一行 {len(item)} 项：{item}")
        s.next(s.fit(item, LIST_W[1:]))
        s.put(1, f"=ROW()-{above}", h="center", v=n)
        for i, value in enumerate(item, 2):
            s.put(i, value if value != "" else None, h={6: "center", 3: "center", 7: "right"}.get(i, "left"))
    s.ws.auto_filter.ref = f"A{above}:{L(s.n)}{s.row}"
    return s.wb


COST = ["序号", "名称", "规格型号", "单位", "数量", "进价\n（元，含税）", "进项\n税率", "成本合计\n（元，不含税）", "报价\n系数", "报价单价\n（元，含税）",
        "报价合价\n（元，含税）", "销项\n税率", "毛利\n（元，不含税）", "备注"]
COST_W = [6, 22, 26, 7, 8, 14, 8, 16, 8, 14, 16, 8, 16, 16]
COST_BLANK = {"标题": "底价单", "客户": "", "项目": "", "编制人": "", "编制日期": "", "最低毛利率": 0.2, "取整": "分",
              "分项": [{"名称": "设备、材料", "销项税率": 0.13, "明细": [["", "", "", "", "", 0.13, "", ""]] * 4},
                      {"名称": "安装、调试", "销项税率": 0.09, "明细": [["", "", "", "", "", "", "", ""]] * 2},
                      {"名称": "软件、技术服务", "销项税率": 0.06, "明细": [["", "", "", "", "", "", "", ""]] * 2},
                      {"名称": "其他成本（差旅、运输、管理，不单独报价）", "销项税率": 0.06, "明细": [["", "", "", "", "", "", 0, ""]] * 2}]}


def cost(v: dict) -> Workbook:
    """成本和底价。毛利两边都不含税；系数 0 的行只算成本。报价单价 = 进价 × 系数，不取整，行合计才四舍五入到分；
    取整 = 元 时单价先取整到元。"""
    if v["取整"] not in ("分", "元"):
        raise ValueError("取整写 分 或 元")
    s = Sheet("底价单", COST_W)
    s.ws.oddHeader.right.text = "内部资料，不外发"
    s.title(v["标题"])
    s.info([(k, v.get(k, "")) for k in ("客户", "编制人", "项目", "编制日期")], 8)
    s.head(COST, 36)
    first = s.row + 1
    sums = [Decimal(0)] * 3
    for k, part in enumerate(v["分项"]):
        s.next()
        s.put(1, "一二三四五六七八九十"[k], bold=True, h="center")
        s.put(2, part["名称"], bold=True, to=s.n)
        start, own = s.row + 1, [Decimal(0)] * 3
        for i, item in enumerate(part["明细"], 1):
            if len(item) != 8:
                raise ValueError(f"底价明细每行 8 项（名称、规格型号、单位、数量、进价、进项税率、报价系数、备注），这一行 {len(item)} 项：{item}")
            name, spec, unit, n, price, rate, factor, note = item
            s.next(s.fit([name, spec, note], [COST_W[1], COST_W[2], COST_W[13]]))
            r = s.row
            paid = money.cents(dec(n) * dec(price) / (1 + dec(rate)))
            each = dec(price) * dec(factor)
            each = money.yuan(each) if v["取整"] == "元" else each
            sale = money.cents(dec(n) * each)
            gain = money.cents(sale / (1 + dec(part["销项税率"]))) - paid
            own = [x + y for x, y in zip(own, (paid, sale, gain))]
            s.put(1, f"=N(A{r - 1})+1", h="center", v=i)
            s.put(2, name), s.put(3, spec), s.put(4, unit, h="center"), s.put(5, number(n), h="right")
            s.put(6, number(price), h="right", fmt="#,##0.00##"), s.put(7, number(rate), h="right", fmt="0%")
            s.put(8, f"=ROUND(E{r}*F{r}/(1+G{r}),2)", h="right", fmt=MONEY, v=paid), s.put(9, number(factor), h="right", fmt="0.00##")
            s.put(10, f"=ROUND(F{r}*I{r},0)" if v["取整"] == "元" else f"=ROUND(F{r}*I{r},8)", h="right", fmt=FINE_MONEY, v=each)
            s.put(11, f"=ROUND(E{r}*J{r},2)", h="right", fmt=MONEY, v=sale)
            s.put(12, part["销项税率"], h="right", fmt="0%")
            s.put(13, f"=ROUND(K{r}/(1+L{r}),2)-H{r}", h="right", fmt=MONEY, v=gain), s.put(14, note)
        s.next()
        s.put(1, "小计", bold=True, h="right", to=7)
        for c in (9, 10, 12, 14):
            s.put(c, "")
        for c, x in zip("HKM", own):
            s.put(ord(c) - 64, f"=SUBTOTAL(9,{c}{start}:{c}{s.row - 1})", bold=True, h="right", fmt=MONEY, v=x)
        sums = [x + y for x, y in zip(sums, own)]
    last = s.row
    s.next(26)
    s.put(1, "合计", bold=True, h="right", to=7)
    for c in (9, 10, 12, 14):
        s.put(c, "")
    h, k, m = (s.put(ord(c) - 64, f"=SUBTOTAL(9,{c}{first}:{c}{last})", bold=True, h="right", fmt=MONEY, v=x) for c, x in zip("HKM", sums))
    for i in range(1, s.n + 1):
        s.ws.cell(s.row, i).border = Border(left=THIN, right=THIN, bottom=THIN, top=THICK)

    def result(label, value, fmt, got=None):
        s.next()
        s.put(1, label, bold=True, h="right", to=10)
        s.put(12, "", to=s.n)
        return s.put(11, value, bold=True, h="right", fmt=fmt, v=got)

    paid, sale, gain = sums
    net = paid + gain
    least = dec(v["最低毛利率"])
    result("毛利率（毛利 ÷ 不含税报价）", f'=IF({h}+{m}=0,"",{m}/({h}+{m}))', "0.0%", gain / net if net else "")
    floor = result("最低毛利率（可改）", v["最低毛利率"], "0.0%")
    result("底价：按最低毛利率算的含税总价", f'=IF({h}+{m}=0,"",ROUND({h}/(1-{floor})*{k}/({h}+{m}),2))', MONEY, money.cents(paid / (1 - least) * sale / net) if net else "")
    return s.wb


KINDS = {"报价单": (quote, QUOTE_BLANK, "报价采购"), "底价单": (cost, COST_BLANK, "报价采购"), "设备清单": (equipment, LIST_BLANK, "清单")}


def make(kind: str, values: dict) -> Workbook:
    build, blank, _ = KINDS[kind]
    if unknown := set(values) - set(blank):
        raise ValueError(f"{kind}里没有：{'、'.join(sorted(unknown))}（有：{'、'.join(blank)}）")
    wb = build({**{k: ([] if isinstance(b, list) else b) for k, b in blank.items()}, **values} if values else blank)
    wb.calculation.fullCalcOnLoad = True
    wb.properties.creator = ""
    wb.properties.title = values.get("标题", blank["标题"])
    return wb


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("kind", nargs="?", choices=list(KINDS))
    p.add_argument("out", nargs="?", type=Path)
    p.add_argument("--values", type=Path)
    p.add_argument("--templates", action="store_true")
    a = p.parse_args(argv)
    if a.templates:
        for kind, (_, _, group) in KINDS.items():
            out = HERE.parent / "data/templates" / group / f"{kind}.xlsx"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(to_bytes(make(kind, {})))
            print(out)
        return 0
    if not a.kind or not a.out or not a.values:
        p.error("要写种类、输出文件和 --values")
    if a.out.exists():
        print(f"已经有 {a.out}，没写", file=sys.stderr)
        return 2
    try:
        wb = make(a.kind, json.loads(a.values.read_text(encoding="utf-8")))
    except (ValueError, KeyError) as e:
        print(f"没写：{e}", file=sys.stderr)
        return 2
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_bytes(to_bytes(wb))
    print(a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
