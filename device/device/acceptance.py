"""安装验收单：按合同清单排列、逐台附铭牌和安装照片的打印表，A4 横向按原尺寸打印。

合同清单可以是合同 .docx 里的工程量清单表，也可以是 .xlsx 的报价、采购清单：取表头有「产品名称」
（或「名称」）和「数量」的那张表，跳过分段行和总计、小计、其中行。设备用识别结果里的「合同项」
（合同清单的产品名称）归到合同项下；没给合同清单时按「合同项」或设备类型分组，合同数量留空。
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from openpyxl import load_workbook

from . import DeviceError
from openpyxl.drawing.image import Image as SheetImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.units import pixels_to_EMU
from openpyxl.worksheet.pagebreak import Break
from openpyxl.worksheet.properties import PageSetupProperties

SHEET = '安装验收单'
# (表头, 列宽)。列宽合计约 27.4 cm，A4 横向左右各留 7.6 mm 时按 100% 打印。
COLUMNS = (('序号', 4), ('产品名称', 12), ('单位', 4), ('合同数量', 5), ('实装数量', 5), ('规格型号', 12),
           ('IMEI / 序列号', 14.5), ('安装位置', 15), ('安装日期', 9.5), ('铭牌照片', 13), ('安装照片', 13),
           ('符合', 4.5), ('不符合', 5.5), ('合格', 4.5), ('不合格', 5.5), ('备注', 10))
GROUPS = {'施工调试': (12, 13), '检测验收': (14, 15)}
CHECKS = (12, 13, 14, 15)
PHOTOS = {'铭牌': 10, '现场': 11}
PARTIES = (('建设单位', 1, 5), ('施工单位', 6, 11), ('检测、验收单位', 12, 16))
SIGN = '项目负责人（签字）：\n\n盖章：\n\n日期：　　　　年　　月　　日'

PHOTO_ROW, PLAIN_ROW, HEAD_ROW = 78, 24, 20  # 行高，pt
TITLE_ROWS = 30 + 18                          # 标题、依据
SIGN_ROWS = 22 + 96
PAGE = 595 - 2 * 36 - 2 * HEAD_ROW            # A4 横向上下边距之内，扣掉每页重复的表头

FACE = '宋体'
EDGE = Side(style='thin')
BORDER = Border(left=EDGE, right=EDGE, top=EDGE, bottom=EDGE)
CENTER = Alignment(horizontal='center', vertical='center', wrap_text=True)
LEFT = Alignment(horizontal='left', vertical='center', wrap_text=True)
TOTALS = re.compile(r'^(总计|合计|小计|其中)')


def _key(name) -> str:
    return re.sub(r'\s+', '', str(name or ''))


def _docx_tables(path: Path) -> list[list[list[str]]]:
    """每张表的行，合并的格子在它跨过的每一列都重复一次。"""
    w = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    with zipfile.ZipFile(path) as z:
        root = ElementTree.fromstring(z.read('word/document.xml'))
    tables = []
    for tbl in root.iter(f'{w}tbl'):
        rows = []
        for tr in tbl.iter(f'{w}tr'):
            row = []
            for tc in tr.findall(f'{w}tc'):
                text = ''.join(t.text or '' for t in tc.iter(f'{w}t')).strip()
                span = tc.find(f'{w}tcPr/{w}gridSpan')
                row += [text] * (int(span.get(f'{w}val')) if span is not None else 1)
            rows.append(row)
        tables.append(rows)
    return tables


def _xlsx_tables(path: Path) -> list[list[list[str]]]:
    book = load_workbook(path, data_only=True)
    return [[['' if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
            for ws in book.worksheets]


def contract_items(path: Path) -> list[dict]:
    """合同清单 → [{序号, 产品名称, 单位, 数量}]。"""
    tables = _docx_tables(path) if path.suffix.lower() == '.docx' else _xlsx_tables(path)
    for rows in tables:
        for h, head in enumerate(rows[:10]):
            names = [_key(c) for c in head]
            col: dict[str, int] = {}
            for i, n in enumerate(names):
                col.setdefault(n, i)  # the first column of a name, as names.index gives
            name_col = next((col[n] for n in ('产品名称', '设备名称', '名称') if n in col), None)
            if name_col is None or '数量' not in col:
                continue
            no, unit, qty, series = col.get('序号'), col.get('单位'), col['数量'], col.get('产品系列')
            items = []
            for row in rows[h + 1:]:
                row = row + [''] * (len(names) - len(row))
                if TOTALS.match(_key(row[0])) or len({c for c in row if c}) < 2:
                    continue
                name = row[name_col] or (row[series] if series is not None else '')
                if not name or TOTALS.match(_key(name)):
                    continue
                count = re.sub(r'[,，\s]', '', row[qty])
                items.append({'序号': row[no] if no is not None else len(items) + 1, '产品名称': name,
                              '单位': row[unit] if unit is not None else '',
                              '数量': int(float(count)) if re.fullmatch(r'\d+(\.0+)?', count) else count or None})
            if items:
                return items
    raise DeviceError(f'{path.name} 里没有表头含「产品名称」和「数量」的清单')


def group(items: list[dict], contract: list[dict] | None) -> list[tuple[dict, list[dict]]]:
    """[(合同项, 设备)]：有合同清单时按清单顺序，设备按「合同项」归入；否则按「合同项」或设备类型分组。"""
    if contract is None:
        groups: dict[str, list[dict]] = {}
        for item in items:
            groups.setdefault(item.get('合同项') or item.get('设备类型') or '其他', []).append(item)
        return [({'序号': i, '产品名称': name, '单位': '', '数量': None}, devices)
                for i, (name, devices) in enumerate(groups.items(), 1)]
    names = {_key(c['产品名称']): c for c in contract}
    lost = [item.get('IMEI码') or item.get('安装位置') for item in items if _key(item.get('合同项')) not in names]
    if lost:
        raise DeviceError(f'这些设备的「合同项」不在合同清单里：{"、".join(map(str, lost))}；'
                         f'合同清单的产品名称：{"、".join(c["产品名称"] for c in contract)}')
    return [(c, [i for i in items if _key(i.get('合同项')) == _key(c['产品名称'])]) for c in contract]


def _photo(sheet, path: Path, row: int, col: int) -> None:
    from PIL import Image

    width = int(COLUMNS[col - 1][1] * 7 + 5) - 8
    height = int(PHOTO_ROW * 96 / 72) - 8
    from .photos import jpeg as _jpeg

    with Image.open(io.BytesIO(_jpeg(path))) as im:
        scale = min(width / im.width, height / im.height)
        w, h = max(1, int(im.width * scale)), max(1, int(im.height * scale))
        data = io.BytesIO()
        im.resize((w * 2, h * 2)).save(data, 'JPEG', quality=80)
    data.seek(0)
    image = SheetImage(data)
    image.width, image.height = w, h
    image.anchor = OneCellAnchor(
        _from=AnchorMarker(col=col - 1, colOff=pixels_to_EMU((width + 8 - w) // 2),
                           row=row - 1, rowOff=pixels_to_EMU((height + 8 - h) // 2)),
        ext=XDRPositiveSize2D(pixels_to_EMU(w), pixels_to_EMU(h)))
    sheet.add_image(image)


def _cell(sheet, row, col, value=None, align=CENTER, size=9, **font):
    cell = sheet.cell(row, col, value)
    cell.font, cell.alignment, cell.border = Font(name=FACE, size=size, **font), align, BORDER
    return cell


def add_sheet(book, groups: list[tuple[dict, list[dict]]], photo_dir: Path, title: str, basis: str = '') -> list[str]:
    """在 book 最前面加安装验收单，返回找不到的照片。"""
    sheet = book.create_sheet(SHEET, 0)
    book.active = 0
    last = len(COLUMNS)
    for i, (_, width) in enumerate(COLUMNS, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last)
    _cell(sheet, 1, 1, f'{title}设备安装验收单', size=16, bold=True).border = Border()
    sheet.row_dimensions[1].height = 30
    sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last)
    _cell(sheet, 2, 1, f'依据：{basis}' if basis else None, LEFT).border = Border()
    sheet.row_dimensions[2].height = 18
    for col, (name, _) in enumerate(COLUMNS, 1):
        if col in CHECKS:
            _cell(sheet, 4, col, name, bold=True)
        else:
            sheet.merge_cells(start_row=3, start_column=col, end_row=4, end_column=col)
            _cell(sheet, 3, col, name, bold=True)
            _cell(sheet, 4, col)
    for name, (a, b) in GROUPS.items():
        sheet.merge_cells(start_row=3, start_column=a, end_row=3, end_column=b)
        _cell(sheet, 3, a, name, bold=True)
        _cell(sheet, 3, b)
    sheet.row_dimensions[3].height = sheet.row_dimensions[4].height = HEAD_ROW

    missing, row, used = [], 5, TITLE_ROWS
    for item, devices in groups:
        heights = [PHOTO_ROW if any((d.get('照片') or {}).get(k) for k in PHOTOS) else PLAIN_ROW
                   for d in devices] or [PLAIN_ROW]
        if used and used + sum(heights) > PAGE:
            sheet.row_breaks.append(Break(id=row - 1))
            used = 0
        span, actual, qty = len(heights), len(devices) or None, item['数量']
        note = ''
        if actual and isinstance(qty, int) and actual != qty:
            note = f'比合同{"多" if actual > qty else "少"} {abs(actual - qty)}{item["单位"]}'
        for col, value in enumerate((item['序号'], item['产品名称'], item['单位'], qty, actual), 1):
            top = Alignment(horizontal='left' if col == 2 else 'center',
                            vertical='top' if span > 1 else 'center', wrap_text=True)
            _cell(sheet, row, col, value, top, bold=bool(note) and col == 5, color='C00000' if note and col == 5 else None)
            for r in range(row + 1, row + span):
                _cell(sheet, r, col)
            if span > 1:
                sheet.merge_cells(start_row=row, start_column=col, end_row=row + span - 1, end_column=col)
        for r, (device, height) in enumerate(zip(devices or [{}], heights), row):
            if used + height > PAGE:
                used = 0
            used += height
            sheet.row_dimensions[r].height = height
            if not device:
                values = (None,) * 4
            else:
                values = (device.get('设备型号') or '—',
                          device.get('IMEI码') or device.get('设备序列号') or '照片无铭牌',
                          device.get('安装位置'), str(device.get('安装日期') or ''))
            for col, value in enumerate(values, 6):
                _cell(sheet, r, col, value, LEFT if col == 8 else CENTER).number_format = '@'
            for kind, col in PHOTOS.items():
                _cell(sheet, r, col)
                files = (device.get('照片') or {}).get(kind) or []
                if files:
                    path = photo_dir / files[0]
                    if path.is_file():
                        _photo(sheet, path, r, col)
                    else:
                        sheet.cell(r, col).value = f'找不到 {files[0]}'
                        missing.append(files[0])
            for col in CHECKS:
                _cell(sheet, r, col, '☐', size=11)
            remark = '；'.join(x for x in (note if r == row else '', device.get('验收备注') or '') if x)
            _cell(sheet, r, last, remark or None, LEFT, size=8)
        row += span

    if used + SIGN_ROWS > PAGE:
        sheet.row_breaks.append(Break(id=row - 1))
    for name, a, b in PARTIES:
        for r, text, align, bold in ((row, name, CENTER, True),
                                     (row + 1, SIGN, Alignment(vertical='center', wrap_text=True, indent=1), False)):
            sheet.merge_cells(start_row=r, start_column=a, end_row=r, end_column=b)
            _cell(sheet, r, a, text, align, size=10, bold=bold)
            for col in range(a + 1, b + 1):
                _cell(sheet, r, col)
    sheet.row_dimensions[row].height, sheet.row_dimensions[row + 1].height = 22, 96

    sheet.print_area = f'A1:{get_column_letter(last)}{row + 1}'
    sheet.print_title_rows = '3:4'
    setup = sheet.page_setup
    setup.paperSize, setup.orientation = sheet.PAPERSIZE_A4, 'landscape'
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    setup.fitToWidth, setup.fitToHeight = 1, 0
    sheet.print_options.horizontalCentered = True
    margins = sheet.page_margins
    margins.left = margins.right = 0.3
    margins.top = margins.bottom = 0.5
    margins.header = margins.footer = 0.2
    sheet.oddFooter.center.text = '第 &P 页，共 &N 页'
    sheet.oddFooter.center.size = 9
    sheet.freeze_panes = 'A5'
    return missing
