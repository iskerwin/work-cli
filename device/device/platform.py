"""数智消防平台：设备批量入库表（生成不改变入库结果），以及人工上传后的结果回填。

入库表只改模板第一张表的数据行（直接改 XML），平台模板里 openpyxl 不认的 x14 下拉得以保留。"""
from __future__ import annotations

import tempfile
from pathlib import Path
from xml.dom import minidom
from zipfile import BadZipFile, ZipFile

from openpyxl.utils import get_column_letter

from . import DeviceError, paths, rules, xl

NAME = '设备批量入库表.xlsx'
PROJECT = '所属项目（设备侧）'
COLUMNS = [f for _, f in xl.FIELDS if f != PROJECT]
RESULT_WORDS = {'成功': '已入库', '已入库': '已入库', '失败': '入库失败', '入库失败': '入库失败'}


def default_template() -> Path:
    return Path.home() / 'Downloads/设备批量入库模板.xls'


def find_template(project: Path | None, given: Path | None = None) -> Path:
    """--template，规则里的模板（项目、公司、全局），公司 01_客户项目 下唯一的入库模板，最后是 ~/Downloads 里的。"""
    if given:
        return given.expanduser().resolve()
    if project is not None and (configured := rules.settings(project).get('模板')):
        return Path(configured).expanduser()
    if project is None and (configured := rules.settings().get('模板')):
        return Path(configured).expanduser()
    if project is not None and (owner := paths.company_of(project)):
        found = [p for p in (owner / paths.CLIENTS).glob('*入库模板*.xls*') if not paths.skipped(p)]
        if len(found) == 1:
            return found[0]
        if found:
            raise DeviceError('有多个平台模板，请用 --template 指定：\n' + '\n'.join(f'  {p}' for p in found))
    return default_template()


def template_info(path: Path) -> dict[str, list[str]]:
    """平台模板里各下拉列的可选值（台账字段 → 值）。"""
    if not path.is_file():
        raise DeviceError(f'找不到模板 {path}，请用 --template 指定平台原模板')
    try:
        book = xl.read_book(path)
    except BadZipFile as exc:
        raise DeviceError('请使用平台原始 OOXML 模板（.xls 或 .xlsx）') from exc
    xl.check_platform_header(book)
    fields = dict(xl.FIELDS)
    return {fields[label]: [str(c.value).strip() for c in book[name][col][int(bool(title)):] if xl.clean(c.value)]
            for _, name, col, title, label in xl.OPTION_LISTS if name in book.sheetnames}


def rows_of(devices: list[dict], options: dict, project_name: str | None) -> list[dict]:
    """设备 → 入库表行：同一 IMEI 的多次读数合并，互相矛盾、带 ?、不在平台选项里、ICCID 格式不对的字段留空待核对。"""
    grouped: dict[str, list[dict]] = {}
    for device in devices:
        imei = str(device.get('IMEI码') or '').strip()
        if not xl.imei_ok(imei):
            print(f"  跳过 {device.get('_来源') or imei}：IMEI 不完整或校验失败（{imei}）")
            continue
        grouped.setdefault(imei, []).append(device)
    if not grouped:
        raise DeviceError('没有读到校验通过的 IMEI，未写入文件。请检查铭牌照片')
    if len(grouped) >= xl.LAST_ROW:
        raise DeviceError(f'每份表最多 {xl.LAST_ROW - 1} 台，请分批')
    out = []
    for imei, shots in grouped.items():
        row = {PROJECT: project_name or shots[0].get(PROJECT) or ''}
        for field in COLUMNS:
            values = {v for shot in shots if (v := str(shot.get(field) or '').strip())}
            value = next(iter(values), '')
            if (len(values) > 1 or '?' in value or (value and field in options and options[field] and value not in options[field])
                    or (value and field == 'ICCID' and not xl.ICCID.fullmatch(value))):
                print(f'  {imei}：{field} 请核对，已留空（{"、".join(sorted(values))}）')
                value = ''
            row[field] = value
        out.append(row)
    return out


def write_template(template: Path, target: Path, rows: list[dict]) -> None:
    """只改第一张表的数据行。"""
    with ZipFile(template) as source, ZipFile(target, 'w') as output:
        with minidom.parseString(source.read('xl/worksheets/sheet1.xml')) as doc:
            data = doc.getElementsByTagNameNS(xl.MAIN, 'sheetData')[0]
            for old in list(data.getElementsByTagNameNS(xl.MAIN, 'row'))[1:]:
                data.removeChild(old)
            for index, record in enumerate(rows, 2):
                row = data.appendChild(doc.createElement('row'))
                row.setAttribute('r', str(index))
                for col, (_, field) in enumerate(xl.FIELDS, 1):
                    if not record.get(field):
                        continue
                    cell = row.appendChild(doc.createElement('c'))
                    cell.setAttribute('r', f'{get_column_letter(col)}{index}')
                    cell.setAttribute('t', 'inlineStr')
                    text = cell.appendChild(doc.createElement('is')).appendChild(doc.createElement('t'))
                    text.appendChild(doc.createTextNode(str(record[field])))
            for dim in doc.getElementsByTagNameNS(xl.MAIN, 'dimension'):
                dim.setAttribute('ref', f'A1:R{len(rows) + 1}')
            for entry in source.infolist():
                output.writestr(entry, doc.toxml(encoding='utf-8') if entry.filename == 'xl/worksheets/sheet1.xml'
                                else source.read(entry))


def payload(template: Path, rows: list[dict]) -> bytes:
    """填好的入库表字节；回读核对一遍。"""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / NAME
        write_template(template, path, rows)
        sheet = xl.read_book(path).worksheets[0]
        if list(sheet.values)[1:] != [tuple(r.get(f) or None for _, f in xl.FIELDS) for r in rows]:
            raise DeviceError('入库表回读不一致，未保存')
        return path.read_bytes()


def platform_records(book) -> list[tuple[int, dict]]:
    """平台入库表（或以前导出的入库表）→ [(行号, {台账字段: 值})]，校验 IMEI。"""
    sheet = book.worksheets[0]
    cols = xl.headers(sheet, 1)
    missing = [p for p in xl.PLATFORM if p not in cols]
    if missing:
        raise DeviceError(f'入库表缺少字段：{"、".join(missing)}')
    rows = [(r, {ledger: xl.clean(sheet.cell(r, cols[p]).value) for p, ledger in xl.FIELDS}) for r in range(2, sheet.max_row + 1)]
    labels = {l: p.lstrip('*') for p, l in xl.FIELDS}
    return xl.collect(rows, lambda ledger: labels[ledger], False)


def result_table(path: Path) -> tuple[set[str], set[str]]:
    """平台结果表：首表首行有 IMEI码（或 *IMEI码）和 结果（或 入库状态），结果填成功或失败。"""
    book = xl.read_book(path)
    sheet = book.worksheets[0]
    head = xl.headers(sheet, 1)
    imei_col = head.get('IMEI码') or head.get('*IMEI码')
    state_col = head.get('结果') or head.get('入库状态')
    if not imei_col or not state_col:
        raise DeviceError('结果表需要 IMEI码、结果（成功或失败）两列')
    success, failed = set(), set()
    for r in range(2, sheet.max_row + 1):
        imei, state = xl.text(sheet.cell(r, imei_col).value), xl.text(sheet.cell(r, state_col).value)
        if not imei and not state:
            continue
        if not imei or state not in RESULT_WORDS:
            raise DeviceError(f'结果表第 {r} 行：需要 IMEI 和 成功/失败')
        (success if RESULT_WORDS[state] == '已入库' else failed).add(imei)
    return success, failed
