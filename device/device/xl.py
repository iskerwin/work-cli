"""Excel 基础：平台字段、IMEI 校验、表格行的读写，以及 openpyxl 存盘时要补回的东西。

平台下发的入库模板是 OOXML，只是后缀写成 .xls；按内容读，不按后缀。"""
from __future__ import annotations

import re
import warnings
from copy import copy
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.formula import ArrayFormula

from . import DeviceError

# (平台字段, 台账字段)，顺序即平台模板 A:R 列顺序；前 6 项为平台必填。
FIELDS = (
    ('*设备类型', '设备类型'),
    ('*设备品牌', '品牌'),
    ('*设备型号', '设备型号'),
    ('*IMEI码', 'IMEI码'),
    ('*设备模型(设备侧要)', '设备模型（设备侧）'),
    ('*所属项目(设备侧要)', '所属项目（设备侧）'),
    ('IMSI码', 'IMSI码'),
    ('SN码', '设备序列号'),
    ('网络类型', '网络类型'),
    ('数据中台', '数据中台'),
    ('SIM卡号', 'ICCID'),
    ('设备3C证书编号', '设备3C证书编号'),
    ('设备生产时间', '设备生产时间'),
    ('设备批次', '设备批次'),
    ('条码编号', '条码编号'),
    ('出库服务商', '出库服务商'),
    ('设备验证码', '设备验证码'),
    ('摄像头接入协议', '摄像头接入协议'),
)
PLATFORM = tuple(p for p, _ in FIELDS)
REQUIRED = FIELDS[:6]
TEXT_FIELDS = {'资产编号', 'IMEI码', 'IMSI码', '设备序列号', 'ICCID', '设备3C证书编号', '设备批次',
               '条码编号', '设备验证码', 'MAC地址', '设备编号', '交接记录编号'}

LEDGER_SHEET, LEDGER_TABLE, HEADER_ROW = '设备台账', '设备清单', 2
PROJECT_SHEET, PROJECT_TABLE, PROJECT_FOLDER = '项目表', '项目清单', '项目文件夹'
LAST_ROW = 2001  # 台账和入库表下拉、条件格式覆盖到的最后一行

# 台账「下拉选项」表 → 平台模板里存放同一列表的位置，以及使用它的平台列。
OPTION_LISTS = (
    ('设备型号表', 'Sheet1', 'A', '设备型号下拉选项', '*设备型号'),
    ('设备类型表', 'Sheet1', 'B', '设备类型下拉选项', '*设备类型'),
    ('设备模型表', 'Sheet1', 'C', '设备模型下拉选项（设备侧）', '*设备模型(设备侧要)'),
    ('所属项目表', 'Sheet1', 'D', '所属项目下拉选项（设备侧）', '*所属项目(设备侧要)'),
    ('网络类型表', 'sheet6', 'A', None, '网络类型'),
    ('数据中台表', 'sheet7', 'A', None, '数据中台'),
)
PROTOCOL_TABLE = '接入协议表'
QUERY_SHEETS = ('设备查询', '维保查询')
MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
TYPES = 'http://schemas.openxmlformats.org/package/2006/content-types'
METADATA = 'xl/metadata.xml'
ICCID = re.compile(r'89\d{2}[0-9A-Z]{15,16}')  # 19 或 20 位；国内卡号里可能有字母

DEVICE_KEY_HELP = '有 IMEI 时直接填 IMEI，否则填 "序列号 xxx"，两者都没有时填 "资产 xxx"（含空格，整项加引号）；新清单也可填设备编号'


def read_book(path: Path, **kw):
    """按内容读：.xls 名字的 OOXML 也能打开。真正的老 .xls 请先另存为 .xlsx（点位表另有读法）。"""
    data = Path(path).read_bytes()
    if data[:2] != b'PK':
        raise DeviceError(f'{Path(path).name} 不是 .xlsx 格式（老 .xls 请先用 Excel 另存为 .xlsx）')
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', message='Data Validation extension is not supported')
        warnings.filterwarnings('ignore', message='Conditional Formatting extension is not supported')
        return load_workbook(BytesIO(data), **kw)


def headers(sheet, row: int = 1) -> dict:
    return {cell.value: cell.column for cell in sheet[row] if cell.value is not None}


def clean(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def text(value) -> str:
    """单元格的文字：日期写成 YYYY-MM-DD，整数形式的小数去掉 .0。"""
    if value is None:
        return ''
    if hasattr(value, 'date') and callable(value.date):
        value = value.date()
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def imei_ok(imei) -> bool:
    imei = str(imei or '')
    if not re.fullmatch(r'\d{15}', imei):
        return False
    total = 0
    for i, ch in enumerate(reversed(imei)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def table_rows(sheet, table):
    _, top, _, bottom = range_boundaries(sheet.tables[table].ref)
    return range(top + 1, bottom + 1)


def take_rows(sheet, table_name, count, ignore=(), limit=None):
    """表格里放 count 条新记录的行：先用空行（ignore 列除外，如序号公式），再在下面按末行样式加行，表格和筛选一起扩大。"""
    table = sheet.tables[table_name]
    left, top, right, last = range_boundaries(table.ref)
    blank = [r for r in range(top + 1, last + 1)
             if all(sheet.cell(r, c).value in (None, '') or c in ignore for c in range(left, right + 1))]
    rows = blank[:count]
    while len(rows) < count:
        last += 1
        if limit and last > limit:
            raise DeviceError(f'{sheet.title}超过第 {limit} 行，请先扩展下拉和条件格式范围')
        for c in range(left, right + 1):
            sheet.cell(last, c)._style = copy(sheet.cell(last - 1, c)._style)
        sheet.row_dimensions[last].height = sheet.row_dimensions[last - 1].height
        rows.append(last)
    table.ref = f'{get_column_letter(left)}{top}:{get_column_letter(right)}{last}'
    if table.autoFilter:
        table.autoFilter.ref = table.ref
    return rows


def option_values(book, table_name):
    if '下拉选项' not in book.sheetnames or table_name not in book['下拉选项'].tables:
        raise DeviceError(f'台账的「下拉选项」表里没有 {table_name}（导出要用它给入库表的下拉列表）')
    sheet = book['下拉选项']
    left, top, _, bottom = range_boundaries(sheet.tables[table_name].ref)
    return [v for r in range(top + 1, bottom + 1) if (v := clean(sheet.cell(r, left).value)) is not None]


def device_key(values) -> str | None:
    """旧识别键：依次取 IMEI、带前缀的序列号或资产编号（旧清单、旧命令的设备参数都用它）。"""
    imei, sn = values.get('IMEI码'), values.get('设备序列号')
    if imei is not None and str(imei) != '':
        return str(imei)
    if sn is not None and str(sn):
        return f'序列号 {sn}'
    return f"资产 {values['资产编号']}" if values.get('资产编号') else None


def collect(rows, label_of, require_all, need_imei=True):
    """rows: [(行号, {字段: 值})] → 校验后的列表；有问题时整体报错。need_imei=False 时没有 IMEI 的设备凭序列号收下。"""
    seen, errors, result = set(), [], []
    for row, values in rows:
        if not any(v is not None for v in values.values()):
            continue
        imei = values['IMEI码']
        imei = str(imei) if imei is not None else ''
        if isinstance(values['IMEI码'], (int, float)):
            errors.append(f'第{row}行 {imei}：IMEI 以数值存储，请改为文本后重新录入')
        issues = []
        by_sn = not imei and not need_imei
        if by_sn and not device_key(values):
            issues.append('没有 IMEI 也没有设备序列号或资产编号，认不出是哪台')
        elif not by_sn and not imei_ok(imei):
            issues.append('IMEI 须为 15 位数字且校验位正确')
        key = device_key(values) or ''
        if key and key in seen:
            issues.append('IMEI 重复' if imei else '设备序列号重复')
        if require_all and not by_sn:
            missing = [label_of(ledger) for _, ledger in REQUIRED if values.get(ledger) is None]
            if missing:
                issues.append('缺少' + '、'.join(missing))
        if issues:
            errors.append(f'第{row}行 {imei or key or "（无 IMEI）"}：' + '，'.join(issues))
        seen.add(key)
        values['IMEI码'] = imei or None
        result.append((row, values))
    if errors:
        raise DeviceError('\n'.join(errors))
    return result


def put(cell, value, field):
    if field in TEXT_FIELDS:
        cell.number_format = '@'
        value = None if value is None else str(value)
    cell.value = value


def write_list(book, sheet_name, col, title, values):
    sheet = book[sheet_name]
    start = 2 if title else 1
    if title:
        sheet[f'{col}1'] = title
    for row in range(start, max(sheet.max_row, start + len(values)) + 1):
        sheet[f'{col}{row}'] = values[row - start] if row - start < len(values) else None
    last = start + max(len(values), 1) - 1
    return f"{sheet_name}!${col}${start}:${col}${last}"


def list_rule(sheet, col, formula):
    rule = DataValidation(type='list', formula1=formula, allow_blank=True, showErrorMessage=True,
                          errorTitle='请选择下拉选项', error='请从下拉列表选择；新选项先在平台配置，再加到台账「下拉选项」。')
    rule.add(f'{col}2:{col}{LAST_ROW}')
    sheet.add_data_validation(rule)


def check_platform_header(book):
    sheet = book.worksheets[0]
    if tuple(c.value for c in sheet[1][:len(PLATFORM)]) != PLATFORM:
        raise DeviceError('平台模板首行字段或顺序与本工具不一致，请核对模板版本')
    return sheet


def save_book(book, path: Path | None = None, metadata_source: Path | None = None) -> bytes:
    """工作簿 → 字节，补回 openpyxl 丢掉的动态数组元数据，让查询页的 FILTER 能溢出。给了 path 就只看不写。"""
    queries = [i for i, s in enumerate(book.worksheets, 1)
               if s.title in QUERY_SHEETS and isinstance(s['A8'].value, ArrayFormula)]
    for index in queries:
        sheet = book.worksheets[index - 1]
        formula = sheet['A8'].value
        left, top, right, bottom = range_boundaries(formula.ref)
        for row in sheet.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right):
            for cell in row:
                if cell.coordinate != 'A8':
                    cell.value = None
        formula.ref = 'A8'
    book.calculation.fullCalcOnLoad = True
    buffer = BytesIO()
    book.save(buffer)
    if not queries or metadata_source is None:
        return buffer.getvalue()
    with ZipFile(metadata_source) as original:
        if METADATA not in original.namelist():
            return buffer.getvalue()
        metadata = original.read(METADATA)
    out = BytesIO()
    with ZipFile(buffer) as source, ZipFile(out, 'w', compression=8) as result:
        for entry in source.infolist():
            xml = source.read(entry)
            if entry.filename == '[Content_Types].xml':
                element = ET.fromstring(xml)
                ET.SubElement(element, f'{{{TYPES}}}Override', PartName='/' + METADATA,
                              ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheetMetadata+xml')
                xml = ET.tostring(element)
            elif entry.filename == 'xl/_rels/workbook.xml.rels':
                element = ET.fromstring(xml)
                ET.SubElement(element, f'{{{REL}}}Relationship', Id='rIdSheetMetadata', Target='metadata.xml',
                              Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/sheetMetadata')
                xml = ET.tostring(element)
            elif entry.filename in {f'xl/worksheets/sheet{i}.xml' for i in queries}:
                xml = xml.replace(b'<c r="A8" ', b'<c r="A8" cm="1" ', 1)
            result.writestr(entry, xml)
        result.writestr(METADATA, metadata)
    return out.getvalue()


def to_bytes(book) -> bytes:
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def lossy_parts(path: Path) -> list[str]:
    """openpyxl 改写时会丢的部件（图形、批注里的图、切片器、宏）：有就要先说，不悄悄丢。"""
    try:
        with ZipFile(path) as z:
            names = z.namelist()
    except (OSError, ValueError):
        return []
    found = []
    for word, label in (('xl/drawings/vmlDrawing', ''), ('xl/drawings/drawing', '图形或图片'), ('xl/slicers', '切片器'),
                        ('xl/vbaProject', '宏'), ('xl/charts', '图表'), ('xl/pivotTables', '数据透视表')):
        if label and any(n.startswith(word) for n in names):
            found.append(label)
    return found
