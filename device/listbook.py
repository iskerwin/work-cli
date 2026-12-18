"""项目设备清单.xlsx：项目级设备明细的唯一编辑来源。

  设备总览   自动生成（每次写入重算，手改会被覆盖）
  逐台设备   一台一行，永久设备编号，多个标识，运行、安装、平台、验收四种状态各自独立
  批量设备   不逐台登记的设备（按数量）
  材料清单   线缆、配件等材料；交接记录编号预留给 stock
  消防平台   按需：平台入库字段
  网络信息   按需：IP、VLAN、交换机端口和凭据引用（密码不进清单，放 vault）
  点位       按需：物理点位档案，和平台回路点位通过字段关联
  照片关联   一张照片可关联多台设备，角色分铭牌、近景、全景
  合同清单   合同数量
  安装批次   每批登记的来源
  变更记录   安装、维护、平台、验收和编辑的履历（只追加）
  下拉选项   隐藏：各状态的取值

改写时按「读入 → 改单元格 → 存回」进行，保留人工加的列、公式、格式和其他表；读入时记下哈希，存回时对不上就停。"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import DeviceError, journal, paths, xl

NAME = '项目设备清单.xlsx'
FORMAT = 'device-list'
VERSION = 2

DEVICE, BULK, MATERIAL, PLATFORM, NETWORK, CONFIG, POINT, PHOTO, CONTRACT, BATCH, LOG, SUMMARY, OPTIONS, META = (
    '逐台设备', '批量设备', '材料清单', '消防平台', '网络信息', '配置备份', '点位', '照片关联', '合同清单', '安装批次', '变更记录',
    '设备总览', '下拉选项', '_device')

IDENT = ('IMEI码', '设备序列号', '资产编号', 'MAC地址', '条码编号')  # 认设备用；ICCID 随换卡变化，不算
COLUMNS = {
    DEVICE: ('设备编号', '系统', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', '资产编号', 'ICCID', 'MAC地址',
             '条码编号', '合同项', '安装位置', '点位编号', '安装批次', '安装日期', '运行状态', '安装状态', '平台状态',
             '验收状态', '验收日期', '来源', '交接记录编号', '旧识别键', '来源目录', '备注'),
    BULK: ('批量编号', '系统', '设备类型', '品牌', '设备型号', '合同项', '数量', '单位', '安装位置', '安装批次', '安装状态',
           '验收状态', '验收日期', '备注'),
    MATERIAL: ('材料编号', '名称', '规格型号', '合同项', '数量', '单位', '用途', '安装批次', '状态', '交接记录编号', '备注'),
    PLATFORM: ('设备编号', '设备模型（设备侧）', '所属项目（设备侧）', 'IMSI码', '网络类型', '数据中台', '设备3C证书编号',
               '设备生产时间', '设备批次', '出库服务商', '设备验证码', '摄像头接入协议', '入库日期', '入库说明'),
    NETWORK: ('设备编号', 'IP地址', '子网掩码', '网关', 'VLAN', '交换机端口', '管理协议', '管理端口', '管理账号', '凭据引用', '备注'),
    # 网络设备的配置备份：只记加密文件的引用和哈希，不放配置正文
    CONFIG: ('配置编号', '设备编号', '版本', '备份日期', '文件引用', '加密方式', '文件哈希', '大小', '备注'),
    POINT: ('点位编号', '点位名称', '系统', '安装位置', '主机号', '回路点位', '当前设备', '状态', '备注'),
    PHOTO: ('照片', '哈希', '角色', '设备编号', '拍摄时间', '水印原文', '确认', '依据', '安装批次', '备注'),
    CONTRACT: ('序号', '产品名称', '规格型号', '单位', '合同数量', '备注'),
    BATCH: ('批次', '来源目录', '登记日期', '设备数'),
    LOG: ('时间', '操作编号', '对象', '类别', '事件', '字段', '原值', '新值', '说明'),
}
KEYS = {DEVICE: '设备编号', BULK: '批量编号', MATERIAL: '材料编号', PLATFORM: '设备编号', NETWORK: '设备编号',
        POINT: '点位编号', BATCH: '批次', CONFIG: '配置编号'}
ON_DEMAND = (PLATFORM, NETWORK, CONFIG, POINT)
ORDER = (SUMMARY, DEVICE, BULK, MATERIAL, PLATFORM, NETWORK, CONFIG, POINT, PHOTO, CONTRACT, BATCH, LOG)
PREFIX = {DEVICE: 'SB', BULK: 'PL', MATERIAL: 'CL', POINT: 'DW', CONFIG: 'PZ'}

# 固定取值和说明：-h、Tab 和清单下拉都用它
SYSTEMS = {'智慧消防': '火灾报警、物联网消防、电气火灾等', '弱电智能化': '网络、安防、广播、会议等'}
RUN = {'在用': '正常运行', '备用': '已到场未启用或备机', '停用': '拆除或更换后停用', '维修中': '在现场维修',
       '送修': '送厂家或维修点', '已回收': '收回库房，可再利用', '已报废': '不再使用'}
INSTALL = {'待安装': '已登记，还没装', '已安装': '装在现场', '已拆除': '从现场拆下'}
PLATFORM_STATE = {'待入库': '还没在平台登记', '已入库': '平台确认成功', '入库失败': '平台返回失败，待重试', '无需入库': '离线或弱电设备，不上消防平台'}
ACCEPT = {'待验收': '还没签收', '已验收': '已签收并登记日期'}
SOURCES = {'采购': '本项目采购', '客户自有': '客户提供的设备', '历史设备': '原有系统留用', '厂家直发': '厂家直接发到现场'}
ROLES = {'铭牌': '能读出编号的标签特写', '近景': '设备安装处', '全景': '含多台设备或整个区域', '其他': '与设备无关或待定'}
CONFIRM = {'待确认': '程序推测的关联，待人工确认', '已确认': '人工确认过，重读不覆盖', '待消歧': '同一水印或位置对应多台，需人工指定'}
PROTOCOLS = {'SSH': '命令行（加密）', 'HTTPS': '网页管理（加密）', 'HTTP': '网页管理（明文，尽量不用）', 'Telnet': '命令行（明文，尽量不用）',
             'SNMP': '网管监控', '串口': 'Console 线本地管理', '厂家平台': '通过厂家云平台或客户端'}
ENCRYPTION = {'vault': '已用 vault 加密保存，文件引用写 vault 里的名称', 'gpg': 'GPG 加密文件', 'age': 'age 加密文件',
              '加密压缩': '带密码的压缩包（密码另存 vault）', '厂家加密': '设备导出时自带加密'}
MATERIAL_STATE = {'已领用': '从库房领出', '已安装': '用在现场', '已退回': '退回库房'}
POINT_STATE = {'在用': '点位上有设备', '空置': '点位暂无设备', '停用': '点位取消'}
STATES = {'运行状态': RUN, '安装状态': INSTALL, '平台状态': PLATFORM_STATE, '验收状态': ACCEPT}
CHOICES = {'系统': SYSTEMS, **STATES, '来源': SOURCES, '角色': ROLES, '确认': CONFIRM}
# 旧清单的取值 → 新清单
OLD_RUN = {'在用': '在用', '停用': '停用', '维修': '维修中', '报废': '已报废'}
OLD_PLATFORM = {'已入库': '已入库', '无需入库': '无需入库', '入库失败': '入库失败', '待入库': '待入库'}
SECRET = re.compile(r'密码|口令|password|passwd|secret|token|私钥', re.I)
SECRET_VALUE = re.compile(rf'(?:{SECRET.pattern})\s*[=:：]\s*\S', re.I)  # 写出了密码本身，而不是凭据引用
HEAD_FILL = PatternFill('solid', fgColor='DDEBF7')


def where(project: Path) -> list[Path]:
    """项目里的有效清单：项目根目录、采购与设备/，再往下找；排除旧版本、历史版本、备份和演练副本。"""
    found = []
    pattern = f'{Path(NAME).stem}*.xlsx'  # 也认「项目设备清单_副本.xlsx」这类改过名的，免得两份各改各的
    for p in (project / NAME, project / '采购与设备' / NAME, *sorted(project.rglob(pattern))):
        if p.is_file() and not p.name.startswith('~$') and not paths.skipped(p.relative_to(project)) and p not in found:
            found.append(p)
    return found


def the_list(project: Path, given: Path | None = None) -> Path | None:
    """项目唯一的有效清单；有多份时停下来让人选。"""
    if given:
        return given.expanduser().resolve()
    found = where(project)
    if len(found) > 1:
        raise DeviceError(f'{project.name} 里有 {len(found)} 份有效的项目设备清单，先确认用哪份（--use <路径>）：\n'
                          + '\n'.join(f'  {p}' for p in found))
    return found[0] if found else None


def new_code(prefix: str, taken: set[str]) -> str:
    """永久编号：前缀加 8 位随机码（Crockford base32），不重复，不复用。"""
    alphabet = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
    while True:
        code = f'{prefix}-' + ''.join(secrets.choice(alphabet) for _ in range(8))
        if code not in taken:
            taken.add(code)
            return code


def now() -> str:
    return datetime.now().isoformat(timespec='seconds').replace('T', ' ')


def clean_value(value) -> str:
    return xl.text(value)


@dataclass
class Row:
    r: int | None  # 工作表里的行号；新行为 None
    values: dict
    dirty: set = field(default_factory=set)


@dataclass
class Table:
    name: str
    head: dict  # 列名 → 列号
    rows: list[Row]
    created: bool = False

    def find(self, key: str, value: str) -> Row | None:
        return next((r for r in self.rows if r.values.get(key) == value), None)


class ListBook:
    """读入一份清单，在内存里改，存成字节交给 journal。"""

    def __init__(self, path: Path, project: Path, book, seen: str | None, fresh: bool):
        self.path, self.project, self.book, self.seen, self.fresh = path, project, book, seen, fresh
        self.tables: dict[str, Table] = {}
        self.changes: list[str] = []
        self.events: list[list] = []
        self.taken: set[str] = set()
        for name in COLUMNS:
            if name in book.sheetnames:
                self.tables[name] = self._read(name)
        for t in self.tables.values():
            key = KEYS.get(t.name)
            if key:
                self.taken |= {r.values.get(key) for r in t.rows if r.values.get(key)}

    # ── 读入 ──
    @classmethod
    def open(cls, project: Path, path: Path | None = None, create: bool = True) -> 'ListBook':
        path = path or the_list(project) or project / NAME
        if (path.parent / f'~${path.name}').exists():
            raise DeviceError(f'{path.name} 正在 Excel 里打开（有 ~${path.name}），先保存关闭再运行')
        if path.is_file():
            book = xl.read_book(path)
            if lost := xl.lossy_parts(path):
                raise DeviceError(f'{path.name} 里有{"、".join(lost)}，改写会丢失；先另存一份不含这些内容的清单，或手工改')
            if DEVICE not in book.sheetnames:
                raise DeviceError(f'{path.name} 还是旧格式（没有「{DEVICE}」表），先接管：device adopt {project}')
            return cls(path, project, book, journal.file_hash(path), False)
        if not create:
            raise DeviceError(f'{project.name} 还没有项目设备清单：device add {project} … 或 device adopt {project}')
        return cls(path, project, template(), None, True)

    def _read(self, name: str) -> Table:
        sheet = self.book[name]
        head = xl.headers(sheet, 1)
        rows = []
        for r in range(2, sheet.max_row + 1):
            values = {c: clean_value(sheet.cell(r, i).value) for c, i in head.items()}
            if any(values.values()):
                rows.append(Row(r, values))
        return Table(name, head, rows)

    def table(self, name: str) -> Table:
        """表；按需的表没有时现在加上。"""
        if name not in self.tables:
            sheet = self.book.create_sheet(name)
            _header(sheet, COLUMNS[name])
            self.tables[name] = Table(name, {c: i for i, c in enumerate(COLUMNS[name], 1)}, [], created=True)
            self.changes.append(f'新增工作表「{name}」')
        return self.tables[name]

    def rows(self, name: str) -> list[dict]:
        return [r.values for r in self.tables[name].rows] if name in self.tables else []

    # ── 设备 ──
    def devices(self) -> list[dict]:
        return self.rows(DEVICE)

    def device(self, ident: str) -> dict:
        row = self.tables[DEVICE].find('设备编号', ident)
        if row is None:
            raise DeviceError(f'清单里没有设备 {ident}')
        return row.values

    def full(self, ident: str) -> dict:
        """一台设备在逐台、消防平台、网络信息三张表里的全部字段。"""
        out = dict(self.device(ident))
        for name in (PLATFORM, NETWORK):
            if name in self.tables and (row := self.tables[name].find('设备编号', ident)):
                out.update({k: v for k, v in row.values.items() if v})
        return out

    def resolve(self, text: str) -> str:
        """设备参数 → 设备编号：设备编号、IMEI、"序列号 x"、"资产 x"、序列号、资产编号、MAC、条码或旧识别键。"""
        text = str(text).strip()
        devices = self.devices()
        if any(d['设备编号'] == text for d in devices):
            return text
        kind, _, value = text.partition(' ')
        probe = {'序列号': '设备序列号', '资产': '资产编号'}.get(kind)
        hits = {d['设备编号'] for d in devices
                if (probe and value and d.get(probe) == value)
                or any(d.get(f) and d.get(f).lower() == text.lower() for f in IDENT)
                or text in (d.get('旧识别键') or '').split('；')}
        if len(hits) == 1:
            return hits.pop()
        if hits:
            raise DeviceError(f'「{text}」对应多台设备：{"、".join(sorted(hits))}，用设备编号指定')
        raise DeviceError(f'项目清单中找不到设备「{text}」。{xl.DEVICE_KEY_HELP}')

    def match(self, values: dict) -> tuple[str | None, list[str]]:
        """按全部标识认设备：(设备编号或 None, 不能合并的原因)。多个标识指向不同设备、同一标识下另一标识不同，都不合并。"""
        hits: dict[str, list[str]] = {}
        for f in IDENT:
            v = values.get(f)
            if not v or '?' in str(v):
                continue
            for d in self.devices():
                if d.get(f) and d[f].lower() == str(v).lower():
                    hits.setdefault(d['设备编号'], []).append(f)
        for key in (values.get('旧识别键') or '').split('；'):
            for d in self.devices():
                if key and key in (d.get('旧识别键') or '').split('；'):
                    hits.setdefault(d['设备编号'], []).append('旧识别键')
        if len(hits) > 1:
            return None, [f'标识指向不同设备，没有合并：' + '；'.join(f'{k}（{"、".join(v)}）' for k, v in hits.items())]
        if not hits:
            return None, []
        ident = next(iter(hits))
        d = self.device(ident)
        clash = [f'{f} 清单是 {d[f]}，本次是 {values[f]}' for f in IDENT
                 if values.get(f) and '?' not in str(values[f]) and d.get(f) and d[f].lower() != str(values[f]).lower()]
        return (None, [f'{ident} 的{"；".join(clash)}，不合并']) if clash else (ident, [])

    def add_device(self, values: dict, why: str = '登记') -> str:
        ident = new_code('SB', self.taken)
        # 弱电设备不上消防平台：没写平台状态时默认无需入库
        platform = '无需入库' if values.get('系统') == '弱电智能化' else '待入库'
        values = {'运行状态': '备用', '安装状态': '待安装', '平台状态': platform, '验收状态': '待验收', **values, '设备编号': ident}
        for f in IDENT:
            if values.get(f) and '?' in str(values[f]):
                raise DeviceError(f'{f}「{values[f]}」还有看不清的字符，核对后再登记')
        self._split_set(ident, values, new=True)
        self.log(ident, '登记', why, '', '', '', ', '.join(f'{k}={v}' for k, v in values.items() if v and k != '设备编号'))
        return ident

    def _split_set(self, ident: str, values: dict, new: bool = False) -> None:
        for name in (DEVICE, PLATFORM, NETWORK):
            part = {k: v for k, v in values.items() if k in COLUMNS[name] and k != '设备编号'}
            if name != DEVICE and not any(part.values()):
                continue
            if name == DEVICE and new:
                self.table(DEVICE).rows.append(Row(None, {'设备编号': ident, **{k: xl.text(v) for k, v in part.items()}},
                                                   set(part) | {'设备编号'}))
                self.changes.append(f'+ {ident} {values.get("设备类型") or ""} {values.get("安装位置") or ""}'.rstrip())
                continue
            for k, v in part.items():
                self.set(name, ident, k, v)

    def set(self, sheet: str, key_value: str, field: str, value, quiet: bool = False) -> bool:
        """改一格；没有这一行（按需的表）时新加一行。返回是否改了。"""
        if SECRET.search(field) or (isinstance(value, str) and SECRET_VALUE.search(value)):
            raise DeviceError('密码和配置正文不进清单；原件放 vault，这里只填「凭据引用」（如 vault 里的文件名）')
        value = xl.text(value)
        t = self.table(sheet)
        key = KEYS[sheet]
        row = t.find(key, key_value)
        if row is None:
            if sheet == DEVICE:
                raise DeviceError(f'清单里没有设备 {key_value}')
            row = Row(None, {key: key_value}, {key})
            t.rows.append(row)
        old = row.values.get(field, '')
        if old == value:
            return False
        if field not in t.head and field not in COLUMNS.get(sheet, ()):
            raise DeviceError(f'「{sheet}」没有「{field}」这一列')
        row.values[field] = value
        row.dirty.add(field)
        if not quiet:
            self.changes.append(f'  {key_value} {field}：{old or "空"} → {value or "空"}')
        return True

    def update(self, ident: str, values: dict, category: str, event: str, note: str = '') -> list[str]:
        """改一台设备的多个字段（自动分到对应的表），每个改动记一条变更记录。返回改了的字段。"""
        changed = []
        for k, v in values.items():
            if k == '设备编号':
                continue
            sheet = next((n for n in (DEVICE, PLATFORM, NETWORK) if k in COLUMNS[n]), None)
            if sheet is None:
                raise DeviceError(f'没有字段「{k}」；可改：{"、".join(c for n in (DEVICE, PLATFORM, NETWORK) for c in COLUMNS[n] if c != "设备编号")}')
            if k in CHOICES and v and v not in CHOICES[k]:
                raise DeviceError(f'{k} 只能是 {"、".join(CHOICES[k])}')
            if k == 'IMEI码' and v and not xl.imei_ok(v):
                raise DeviceError(f'IMEI「{v}」须为 15 位数字且校验位正确')
            old = self.full(ident).get(k, '')
            if self.set(sheet, ident, k, v):
                changed.append(k)
                self.log(ident, category, event, k, old, xl.text(v), note)
        return changed

    # ── 其他表 ──
    def add_row(self, sheet: str, values: dict, why: str = '登记') -> str:
        t = self.table(sheet)
        key = KEYS.get(sheet)
        if key and not values.get(key):
            values = {**values, key: new_code(PREFIX.get(sheet, 'X'), self.taken)}
        if key and t.find(key, values[key]):
            raise DeviceError(f'「{sheet}」已经有 {values[key]}')
        unknown = [k for k in values if k not in COLUMNS[sheet] and k not in t.head]
        if unknown:
            raise DeviceError(f'「{sheet}」没有这些列：{"、".join(unknown)}；可填：{"、".join(COLUMNS[sheet])}')
        t.rows.append(Row(None, {k: xl.text(v) for k, v in values.items()}, set(values)))
        label = values.get(key) if key else values.get('照片') or ''
        self.changes.append(f'+ {sheet} {label} {values.get("名称") or values.get("设备类型") or values.get("点位名称") or values.get("设备编号") or ""}'.rstrip())
        if sheet not in (PHOTO, LOG):
            self.log(label, '登记', why, '', '', '', ', '.join(f'{k}={v}' for k, v in values.items() if v and k != key))
        return label

    def log(self, obj: str, category: str, event: str, fld: str, old: str, new: str, note: str = '') -> None:
        self.events.append([now(), '', obj, category, event, fld, old, new, note])

    def photo_links(self, ident: str | None = None) -> list[dict]:
        return [r for r in self.rows(PHOTO) if ident is None or r.get('设备编号') == ident]

    def link_photo(self, photo: str, ident: str, role: str, state: str, basis: str, **more) -> bool:
        """照片和设备的一条关联；已有同一照片、设备、角色时只在确认状态变化时更新，重复运行不加行。"""
        if role not in ROLES:
            raise DeviceError(f'照片角色只能是 {"、".join(ROLES)}')
        t = self.table(PHOTO)
        for row in t.rows:
            v = row.values
            if v.get('照片') == photo and v.get('设备编号') == ident and v.get('角色') == role:
                if v.get('确认') != state and v.get('确认') != '已确认':
                    v['确认'] = state
                    row.dirty.add('确认')
                    self.changes.append(f'  照片 {photo} → {ident or "（待指定）"} {role}：{state}')
                    return True
                return False
        values = {'照片': photo, '角色': role, '设备编号': ident, '确认': state, '依据': basis, **more}
        t.rows.append(Row(None, {k: xl.text(v) for k, v in values.items()}, set(values)))
        self.changes.append(f'+ 照片 {photo} → {ident or "（待指定）"} {role}（{state}）')
        return True

    # ── 存回 ──
    def save(self, op_ref: str) -> bytes:
        for e in self.events:
            e[1] = op_ref
        if self.events:
            t = self.table(LOG)
            for e in self.events:
                t.rows.append(Row(None, dict(zip(COLUMNS[LOG], e)), set(COLUMNS[LOG])))
        for name, t in self.tables.items():
            sheet = self.book[name]
            for fld in {f for r in t.rows for f in r.dirty} - t.head.keys():
                col = sheet.max_column + 1 if any(c.value is not None for c in sheet[1]) else 1
                cell = sheet.cell(1, col, fld)
                cell.font, cell.fill = Font(bold=True), HEAD_FILL
                sheet.column_dimensions[get_column_letter(col)].width = max(10, min(28, len(fld) * 2 + 4))
                t.head[fld] = col
            next_row = max([r.r for r in t.rows if r.r] + [1]) + 1
            for row in t.rows:
                if not row.dirty:
                    continue
                if row.r is None:
                    while any(sheet.cell(next_row, c).value is not None for c in t.head.values()):
                        next_row += 1
                    row.r, next_row = next_row, next_row + 1
                for fld in row.dirty:
                    cell = sheet.cell(row.r, t.head[fld])
                    value = row.values.get(fld) or None
                    if value is not None and fld in xl.TEXT_FIELDS:
                        cell.number_format = '@'
                    cell.value = value
                    if isinstance(value, str):
                        cell.data_type = 's'
                row.dirty = set()
        self._summary()
        self._meta()
        self.events = []
        return xl.to_bytes(self.book)

    def _meta(self) -> None:
        if META not in self.book.sheetnames:
            sheet = self.book.create_sheet(META)
            sheet.sheet_state = 'veryHidden'
            sheet.append(['格式', FORMAT])
            sheet.append(['版本', VERSION])

    def _summary(self) -> None:
        """设备总览：按系统和设备类型计数，各状态分列；批量设备按数量；材料按条数。"""
        if SUMMARY in self.book.sheetnames:
            del self.book[SUMMARY]
        sheet = self.book.create_sheet(SUMMARY, 0)
        sheet.append(['设备总览（自动生成，每次写入重算，手改会被覆盖）'])
        sheet['A1'].font = Font(bold=True, size=13)
        head = ['系统', '设备类型', '逐台', '已安装', '已入库', '已验收', '维修中或送修', '已拆除', '批量数量']
        sheet.append(head)
        groups: dict[tuple, list] = {}
        for d in self.devices():
            g = groups.setdefault((d.get('系统') or '', d.get('设备类型') or '待补类型'), [0, 0, 0, 0, 0, 0, 0])
            g[0] += 1
            g[1] += d.get('安装状态') == '已安装'
            g[2] += d.get('平台状态') == '已入库'
            g[3] += d.get('验收状态') == '已验收'
            g[4] += d.get('运行状态') in ('维修中', '送修')
            g[5] += d.get('安装状态') == '已拆除'
        for b in self.rows(BULK):
            g = groups.setdefault((b.get('系统') or '', b.get('设备类型') or '待补类型'), [0, 0, 0, 0, 0, 0, 0])
            try:
                g[6] += int(float(b.get('数量') or 0))
            except ValueError:
                pass
        for (system, kind), g in sorted(groups.items()):
            sheet.append([system, kind, *g])
        total = [sum(g[i] for g in groups.values()) for i in range(7)]
        sheet.append(['合计', '', *total])
        sheet.append([])
        sheet.append(['材料', f'{len(self.rows(MATERIAL))} 条'])
        sheet.append(['点位', f'{len(self.rows(POINT))} 个'])
        waiting = sum(1 for p in self.rows(PHOTO) if p.get('确认') in ('待确认', '待消歧'))
        sheet.append(['待确认照片关联', f'{waiting} 条'])
        for cell in sheet[2]:
            cell.font, cell.fill = Font(bold=True), HEAD_FILL
        for i, w in enumerate((12, 18, 8, 8, 8, 8, 12, 8, 10), 1):
            sheet.column_dimensions[get_column_letter(i)].width = w
        self.book.active = 0


def _header(sheet, columns) -> None:
    sheet.append(list(columns))
    for i, cell in enumerate(sheet[1], 1):
        cell.font, cell.fill = Font(bold=True), HEAD_FILL
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        sheet.column_dimensions[get_column_letter(i)].width = max(10, min(24, len(str(cell.value)) * 2 + 4))
    sheet.freeze_panes = 'B2'


def template(on_demand: tuple[str, ...] = ()) -> Workbook:
    """新清单：各表表头，状态列带下拉（取值放在隐藏的下拉选项表）。"""
    wb = Workbook()
    wb.remove(wb.active)
    for name in ORDER:
        if name == SUMMARY or (name in ON_DEMAND and name not in on_demand):
            continue
        _header(wb.create_sheet(name), COLUMNS[name])
    opts = wb.create_sheet(OPTIONS)
    opts.sheet_state = 'hidden'
    lists = {**{k: (DEVICE, v) for k, v in CHOICES.items() if k in COLUMNS[DEVICE]},
             '材料状态': (MATERIAL, MATERIAL_STATE), '照片角色': (PHOTO, ROLES), '关联确认': (PHOTO, CONFIRM)}
    column_of = {'材料状态': '状态', '照片角色': '角色', '关联确认': '确认'}
    for n, (label, (sheet_name, values)) in enumerate(lists.items(), 1):
        letter = get_column_letter(n)
        opts.cell(1, n, label)
        for r, v in enumerate(values, 2):
            opts.cell(r, n, v)
        col = column_of.get(label, label)
        target = get_column_letter(COLUMNS[sheet_name].index(col) + 1)
        dv = DataValidation(type='list', formula1=f'={OPTIONS}!${letter}$2:${letter}${len(values) + 1}', allow_blank=True)
        dv.add(f'{target}2:{target}{xl.LAST_ROW}')
        wb[sheet_name].add_data_validation(dv)
    return wb


def today() -> str:
    return date.today().isoformat()
