"""device 命令行：正式命令 list show add edit scan point install platform accept service backup check ledger adopt config
history undo；desk 时期的命令和中文别名照常可用（换成正式命令执行）。

显示现状、下一步和常用任务；会改文件的命令先预览，-y 直接执行，-n 仅预览。"""
from __future__ import annotations

import argparse
from . import usage
import contextlib
import io
import re
import sys
from pathlib import Path

from . import DeviceError, commands as cmds, batchflow, describe, home, index, listbook as lb, rules, ui

COMMANDS = {
    'list': '列出设备，或目录里的表格', 'show': '查看设备或项目的详情和履历', 'add': '登记设备、批量设备、材料、点位或合同项',
    'edit': '修改安装批次或项目清单里的设备', 'scan': '识别安装照片并生成设备安装记录', 'point': '管理物理点位档案',
    'install': '登记安装、移机或拆除', 'platform': '平台入库表、入库结果和消防主机点位表', 'accept': '生成验收单或登记签收日期',
    'service': '登记维修、送修、更换、回收、质保或报废', 'backup': '清单备份，网络设备配置备份和管理方式', 'check': '检查清单、标识冲突和索引',
    'ledger': '公司台账：独立汇总、汇总进台账或拆分', 'adopt': '接管旧清单、安装记录和台账', 'config': '查看或设置设备规则',
    'history': '查看操作历史', 'undo': '撤销指定操作（先检查后续改动）',
}
GROUPS = [('安装与入库', ['scan', 'edit', 'install', 'platform']), ('清单与台账', ['list', 'show', 'add', 'point', 'ledger', 'adopt']),
          ('验收与维护', ['accept', 'service', 'backup', 'check']), ('系统设置', ['config']), ('操作记录', ['history', 'undo'])]
# desk 时期的写法 → 正式命令
LEGACY = {'batch': ['platform', 'export'], '入库表': ['platform', 'export'], 'import': ['platform', 'import'],
          '回填': ['platform', 'import'], 'collect': ['ledger', 'collect'], '汇总': ['ledger', 'collect'],
          'split': ['ledger', 'split'], '拆分': ['ledger', 'split'], 'points': ['platform', 'points'], '点位': ['platform', 'points'],
          'status': ['list', '--files'], '文件': ['list', '--files'], '进度': ['list', '--files'], '读照片': ['scan'],
          '补充': ['edit'], '验收': ['accept'], '规则': ['config']}
LEGACY_NOTE = {'batch': '生成平台入库表', 'import': '回填入库结果', 'collect': '汇总进公司台账', 'split': '拆分公司台账',
               'change': '登记移机、维修、恢复、拆除或更换', 'points': '转换消防主机点位表', 'status': '列出目录里的表格'}

# 固定取值的说明：-h 和 Tab 都用它
YES_NO = {'-y': '跳过确认，直接执行', '-n': '仅预览改动，不执行', '-h': '显示用法'}
VIEW = index.VIEWS
KIND = {'设备': '逐台登记，生成永久设备编号', '批量': '按数量登记，不逐台', '材料': '线缆、配件等材料', '点位': '物理点位档案（可选）', '合同': '合同清单的一项'}
TARGET = {'批次': '改照片目录里的设备安装记录', '清单': '改项目设备清单里的正式设备'}
ROLE = lb.ROLES
POINT_ACTION = {'list': '列出点位', 'add': '新增点位', 'edit': '修改点位字段', 'link': '把设备关联到点位', 'unlink': '解除点位上的设备',
                'import': '从平台点位导入表建点位（按回路点位去重）'}
INSTALL_ACTION = {'安装': '装到现场（需位置或点位）', '移机': '换到新位置或点位', '拆除': '从现场拆下，运行状态改停用'}
SERVICE_ACTION = {'维修': '运行状态改维修中', '恢复': '修好后恢复在用', '送修': '送厂家维修，并从现场拆下', '回收': '收回库房，并拆下',
                  '质保': '只记一条质保履历', '报废': '不再使用，并拆下', '更换': '换下旧设备，新设备装到原位置和点位'}
OLD_STATE = {'停用': '换下后停用', '送修': '换下后送修', '已回收': '换下后收回库房', '已报废': '换下后报废'}
PLATFORM_ACTION = {'export': '生成平台设备批量入库表（不改变入库状态）', 'import': '按平台结果回填，或把入库表、待确认清单写进清单',
                   'points': '把消防主机点位表转成平台点位导入表'}
ORIGIN = {'photos': '根据照片目录（先识别新照片）', 'list': '根据项目设备清单（待入库和入库失败的）', 'ledger': '根据公司台账'}
ACCEPT_STYLE = {'安装': '按合同逐台附铭牌和安装照片，A4 横向签字', '材料': '材料清单和设备清单', '增项': '合同外的设备', '核对': '合同数量与实装数量对比'}
BACKUP_ACTION = {'清单': '备份项目设备清单 Excel（默认）', 'config': '登记网络设备的一版加密配置备份（只记引用）',
                 'versions': '查看配置备份版本和管理方式（不显示密码）', 'access': '登记管理协议、端口、账号和凭据引用'}
LEDGER_ACTION = {'export': '各项目清单 → 独立汇总表（不碰台账）', 'collect': '各项目清单 → 台账下一版（先报冲突，提交前核对基准）',
                 'split': '台账 → 各项目新清单（迁移一次）'}
CHANNEL = rules.CHANNELS
# --set 可写的字段（设备编号由程序生成，不在这里）；状态等字段的取值另见 lb.CHOICES
FIELD = {'系统': '智慧消防或弱电智能化', '设备类型': '如 烟感、电气火灾探测器、摄像机', '品牌': '设备品牌', '设备型号': '铭牌上的型号',
         'IMEI码': '15 位，带校验位', '设备序列号': '铭牌上的 SN', '资产编号': '甲方或公司贴的资产号', 'ICCID': 'SIM 卡号，换卡后更新',
         'MAC地址': '网络设备的 MAC', '条码编号': '其他条码', '合同项': '对应合同清单的产品名称', '安装位置': '现场位置',
         '点位编号': '物理点位（可选）', '安装批次': '安装批次名称', '安装日期': 'YYYY-MM-DD', '运行状态': '设备是否在用',
         '安装状态': '是否装在现场', '平台状态': '消防平台入库情况', '验收状态': '是否验收', '验收日期': 'YYYY-MM-DD',
         '来源': '设备从哪来', '交接记录编号': '领用、退回的交接单号（以后对接 stock）', '备注': '其他说明',
         '设备模型（设备侧）': '平台的设备模型', '所属项目（设备侧）': '平台里的所属项目', 'IMSI码': 'SIM 卡的 IMSI',
         '网络类型': '如 NB-IoT、4G', '设备生产时间': 'YYYY-MM-DD', 'IP地址': '网络信息表', '凭据引用': 'vault 里的条目名（不写密码）',
         # 消防平台、网络信息的其他列
         '数据中台': '平台的数据中台', '设备3C证书编号': '3C 证书编号', '设备批次': '厂家批次', '出库服务商': '出库的服务商',
         '设备验证码': '摄像头等的验证码', '摄像头接入协议': '如 GB28181', '入库日期': 'YYYY-MM-DD', '入库说明': '入库时的说明',
         '子网掩码': '如 255.255.255.0', '网关': '默认网关', 'VLAN': 'VLAN 号', '交换机端口': '接在哪台交换机哪个口',
         '管理协议': '怎么登录管理', '管理端口': '管理端口号', '管理账号': '账号名（不写密码）',
         # 批量、材料、合同、点位
         '数量': '批量、材料的数量', '单位': '如 台、个、米', '名称': '材料名称', '规格型号': '材料或合同项的规格',
         '用途': '材料用在哪', '状态': '材料或点位的状态', '产品名称': '合同清单的产品名称', '合同数量': '合同里的数量',
         '序号': '合同清单的序号（默认自动）', '点位名称': '点位叫什么', '主机号': '消防主机号', '回路点位': '平台的回路点位编码',
         # 设备安装记录（照片批次）
         '入库状态': '安装记录里的入库情况', '待核对': '核对说明（留空表示已核实）'}
# 取值固定的字段：-h 和 Tab 逐项说明
VALUES = {**{k: v for k, v in lb.CHOICES.items() if k in FIELD}, '管理协议': lb.PROTOCOLS,
          '状态': {**{k: f'材料：{v}' for k, v in lb.MATERIAL_STATE.items()}, **{k: f'点位：{v}' for k, v in lb.POINT_STATE.items()}},
          '入库状态': {'待入库': '还没上传平台', '无需入库': '离线或弱电设备，不上平台', '入库失败': '平台返回失败，待重试'}}
HOSTS: dict[str, str] = {}


def host_words() -> dict[str, str]:
    if not HOSTS:
        import tomllib

        data = tomllib.loads((Path(__file__).with_name('points.toml')).read_text(encoding='utf-8'))
        HOSTS.update({h['id']: f'{h["status"]}：{h["models"]}' for h in data['host']})
    return HOSTS


ARG_ERRORS = [(r'^argument ([^:]+): ', r'\1：'), (r"invalid choice: '?([^' ]+)'? \(choose from (.*)\)", r'没有「\1」这一项；可选：\2'),
              (r'expected one argument', '后面要跟一个值'), (r'unrecognized arguments: ', '不认识 '),
              (r'the following arguments are required: ', '还要输入 '), (r'ambiguous option: (\S+) could match (.*)', r'\1 不明确，可能是 \2')]


COMMANDS.update(usage.COMMANDS)
GROUPS.append(("使用说明", list(usage.COMMANDS)))


class Parser(argparse.ArgumentParser):
    """-h 的末尾逐个说明固定取值；报错用中文，退出码 2。"""

    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, 'add_help': False, 'formatter_class': argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = '选项', '参数'

    def words(self, *names, words: dict[str, str], **kw):
        action = self.add_argument(*names, choices=list(words), **kw)
        action.words = words
        return action

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise DeviceError(f'{message}\n用法见 {self.prog} -h')

    def format_help(self) -> str:
        text = super().format_help().replace('usage: ', '用法：', 1)
        text = re.sub(r'^(参数|选项|命令):$', r'\1', text, flags=re.M)
        for x in self._actions:
            if getattr(x, 'fields', None):
                text += f'\n{x.option_strings[0]} 可写的字段\n' + '\n'.join(f'  {ui.pad(k, 20)}{v}' for k, v in x.fields.items()) + '\n'
                for name, table in VALUES.items():
                    if name in x.fields:
                        text += f'\n{name}= 可选\n' + '\n'.join(f'  {ui.pad(k, 16)}{v}' for k, v in table.items()) + '\n'
            if getattr(x, 'keys', None):
                text += f'\n{x.option_strings[0]} 可设的键\n' + '\n'.join(f'  {ui.pad(k, 16)}{v}' for k, v in x.keys.items()) + '\n'
            if hasattr(x, 'words'):
                flag = x.option_strings[0] if x.option_strings else f'<{x.metavar or x.dest}>'
                wide = max(16, *(ui.width(k) + 2 for k in x.words))
                rows = '\n'.join(f'  {ui.pad(k, wide)}{v}' for k, v in x.words.items())
                text += f'\n{flag} 可选\n{rows}\n'
        return text


def parser() -> Parser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('-h', '--help', action='help', help='显示用法')
    common.add_argument('--root', metavar='目录', default=argparse.SUPPRESS, help='指定公司文件夹所在的根目录（默认取设置）')
    common.add_argument('--json', action='store_true', default=argparse.SUPPRESS, help='输出 JSON（给脚本和 AI）')
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument('-y', '--yes', action='store_true', help='跳过确认，直接执行')
    write.add_argument('-n', '--dry-run', action='store_true', help='仅预览改动，不执行')
    groups = '\n\n'.join(f'{g}\n' + '\n'.join(f'  device {ui.pad(n, 14)}{COMMANDS[n]}' for n in names) for g, names in GROUPS)
    top = Parser(prog='device', parents=[common], usage='device [<命令>] [-h] [--root 目录] [--json]',
                 description='device：智慧消防及弱电智能化设备，从安装照片到验收和维护\n\n'
                             f'  device           显示现状、下一步和常用任务\n\n{groups}',
                 epilog=describe.shown('') + '\n\n会改文件的命令先列出预览，确认后执行；-n 仅预览，-y 跳过确认（检查照做）。\n'
                        '退出码：0 完成或仅预览，1 有待处理事项或冲突，2 出错，3 没有执行（没有确认，或非交互时缺 -y），130 中断。\n\n'
                        'device <命令> -h 查看每个命令的用法。\n'
                        'desk 时期的 batch、import、collect、split、change、points、status 和中文别名照常可用。\n'
                        '--describe、--describe-commands 供 can 读取，--print-completion zsh 输出 zsh 补全（zsh 可省略）。')
    sub = top.add_subparsers(dest='command', metavar='<命令>', help=argparse.SUPPRESS, parser_class=Parser)

    def cmd(name, *parents, run=None):
        c = sub.add_parser(name, help=COMMANDS[name], description=f'device {name}：{COMMANDS[name]}', parents=[common, *parents],
                           epilog=describe.shown(name))
        c.set_defaults(run=run or getattr(cmds, f'cmd_{name}'))
        return c

    def use(c):
        c.add_argument('--use', type=Path, metavar='清单', help='项目里有多份有效清单时指定用哪份')

    c = cmd('list')
    c.add_argument('目录', nargs='?', help='项目或任意目录（省略时列出根目录下全部设备）')
    c.words('--view', words=VIEW, metavar='视图', default='全部', help='指定视图（默认全部）')
    c.add_argument('--query', metavar='关键词', help='按编号、类型、位置等筛选（空格分隔多个词）')
    c.add_argument('--ident', metavar='标识', help='跨项目精确查找（IMEI、SN、MAC、资产编号、设备编号；可写 "SN xxx"、"MAC xxx"）')
    c.add_argument('--files', action='store_true', help='只列出目录里的 Excel 表格')
    use(c)
    c = cmd('show')
    c.add_argument('目标', metavar='设备或项目', help='设备编号、IMEI、"序列号 xxx"、"资产 xxx"，或项目目录')
    c.add_argument('--project', metavar='项目', help='在这个项目里找设备（默认按索引在全部项目里找）')
    c = cmd('add', write)
    c.add_argument('项目', help='项目目录或名称')
    c.words('--kind', words=KIND, metavar='类别', default='设备', help='指定登记的类别（默认设备）')
    c.add_argument('--set', action='append', metavar='字段=值', help='填写字段（可重复）').fields = FIELD
    use(c)
    c = cmd('edit', write)
    c.add_argument('目录', type=Path, help='照片目录（改安装批次）或项目目录（改项目清单）')
    c.words('--in', dest='target', words=TARGET, metavar='对象', help='指定改安装批次还是项目清单（默认按目录判断）')
    c.add_argument('--device', action='append', metavar='设备编号', help='指定要修改的设备（可重复，默认整批或全部，先列出影响范围）')
    c.add_argument('--set', action='append', metavar='字段=值', help='设置字段（可重复，值留空为清除）').fields = FIELD
    c.add_argument('--photo', metavar='照片', help='指定要关联的照片（文件名，项目清单里写项目内的相对路径）')
    c.add_argument('--link', action='append', metavar='设备编号', help='把 --photo 关联到设备（可重复，人工确认，重读不覆盖）')
    c.add_argument('--unlink', action='append', metavar='设备编号', help='排除 --photo 与设备的关联（可重复）')
    c.words('--role', words=ROLE, metavar='角色', help='照片角色（默认近景）')
    c.add_argument('--project', type=Path, metavar='项目目录', help='外部照片目录所属的项目')
    c.add_argument('--template', type=Path, metavar='模板文件', help='指定平台入库模板（取下拉选项）')
    c.add_argument('--project-name', metavar='平台项目', help='指定平台里的所属项目（设备侧）')
    c.add_argument('--batch-name', metavar='批次名', help='指定安装批次名称')
    c.add_argument('--note', metavar='说明', help='写进变更记录的说明')
    use(c)
    c = cmd('scan', write, run=lambda a: batchflow.records_flow(a))
    c.add_argument('目录', type=Path, help='照片目录或项目目录（只读本层照片，原照片不动）')
    c.add_argument('--project', type=Path, metavar='项目目录', help='外部照片目录所属的项目')
    c.add_argument('--batch-name', metavar='批次名', help='指定安装批次名称（默认项目内相对路径）')
    c.add_argument('--project-name', metavar='平台项目', help='指定平台里的所属项目（设备侧）')
    c.add_argument('--template', type=Path, metavar='模板文件', help='指定平台入库模板（取下拉选项）')
    c.add_argument('--set', action='append', metavar='字段=值', help='补充整批设备的字段（单台修改请用 device edit）').fields = FIELD
    g = c.add_mutually_exclusive_group()
    g.add_argument('--model', choices=list(CHANNEL), metavar='渠道', help='指定读图渠道（默认取设置，发送前先确认张数）').words = CHANNEL
    g.add_argument('--from-read', type=Path, metavar='识别结果目录', help='复用旧版 read 的本地识别结果，不发送照片')
    c.add_argument('--refresh', action='store_true', help='重新识别全部照片（人工改过的字段和确认过的关联保留）')
    c.set_defaults(device=None, photo=None)
    c = cmd('point', write)
    c.add_argument('项目', help='项目目录或名称')
    c.words('动作', words=POINT_ACTION, metavar='动作', nargs='?', default='list', help='要做的事（默认 list）')
    c.add_argument('点位', nargs='?', help='点位编号（import 时为点位导入表）')
    c.add_argument('--set', action='append', metavar='字段=值', help='点位字段（可重复，如 点位名称=一层走廊）').fields = FIELD
    c.add_argument('--device', action='append', metavar='设备编号', help='link、unlink 的设备')
    use(c)
    c = cmd('install', write)
    c.add_argument('项目', help='项目目录或名称')
    c.add_argument('设备', help=cmds.xl.DEVICE_KEY_HELP)
    c.words('动作', words=INSTALL_ACTION, metavar='动作', help='安装、移机或拆除')
    c.add_argument('--location', metavar='安装位置', help='新的安装位置')
    c.add_argument('--point', metavar='点位编号', help='装到的点位（点位可选）')
    c.add_argument('--date', metavar='YYYY-MM-DD', help='发生日期（默认今天）')
    c.add_argument('--note', metavar='说明', help='原因或说明')
    use(c)
    c = cmd('platform', write)
    c.words('动作', words=PLATFORM_ACTION, metavar='动作', help='export、import 或 points')
    c.add_argument('来源', nargs='?', type=Path, help='export：照片目录、项目或台账；import：照片目录、入库表或待确认清单；points：主机点位表')
    c.add_argument('模板', nargs='?', type=Path, help='export：平台模板或历史入库表；import：公司台账；points：平台点位导入模版')
    c.words('--from', dest='origin', words=ORIGIN, metavar='来源', help='export 根据什么生成（默认按来源判断）')
    c.add_argument('--project', type=Path, metavar='项目目录', help='所属项目')
    c.add_argument('--template', type=Path, metavar='模板文件', help='指定平台入库模板')
    c.add_argument('--project-name', metavar='平台项目', help='指定平台里的所属项目（设备侧）')
    c.add_argument('--batch-name', metavar='批次名', help='指定安装批次名称')
    c.add_argument('--set', action='append', metavar='字段=值', help='补充整批设备的字段').fields = FIELD
    c.add_argument('--device', action='append', metavar='设备编号', help='只导出指定设备（可重复）')
    g = c.add_mutually_exclusive_group()
    g.add_argument('--model', choices=list(CHANNEL), metavar='渠道', help='指定读图渠道（照片来源时）').words = CHANNEL
    g.add_argument('--from-read', type=Path, metavar='识别结果目录', help='复用旧版 read 的本地识别结果')
    c.add_argument('--refresh', action='store_true', help='重新识别全部照片')
    c.add_argument('--overwrite', action='store_true', help='允许直接覆盖已有入库表（配合 -y 使用）')
    c.add_argument('--new-version', action='store_true', help='另存新版入库表，文件名附加时间戳')
    c.add_argument('--ready', action='store_true', help='仅导出必填项齐全的设备')
    c.add_argument('--pending', action='store_true', help='仅导出尚未入库的设备')
    c.add_argument('--draft', action='store_true', help='允许导出缺少必填项的草稿')
    c.add_argument('-o', '--output', type=Path, metavar='文件', help='指定输出文件（不覆盖已有文件）')
    c.add_argument('--all-success', action='store_true', help='import：确认这份表或上次导出的设备全部入库成功')
    c.add_argument('--success', action='append', metavar='IMEI', help='import：入库成功的设备（可重复）')
    c.add_argument('--failed', action='append', metavar='IMEI', help='import：入库失败的设备（可重复）')
    c.add_argument('--result', type=Path, metavar='结果表', help='import：平台结果表（含 IMEI码、结果两列）')
    c.add_argument('--update', action='store_true', help='import：允许覆盖清单里已有的不同值')
    c.add_argument('--sync', action='store_true', help='import：之后汇总进公司台账（另一次操作，单独撤销）')
    c.add_argument('--host', metavar='主机规则', help='points：主机编码规则（--list 查看）').words = host_words()
    c.add_argument('--host-no', metavar='主机号', help='points：平台消控室向导填的主机号，与点位表核对')
    c.add_argument('--keep-missing', action='store_true', help='points：缺注释的点也导入，位置写待补注释')
    c.add_argument('--list', dest='list_hosts', action='store_true', help='points：列出各主机编码规则和验证状态')
    c.set_defaults(photo=None, target=None)
    c = cmd('accept', write)
    c.add_argument('项目', help='项目目录或名称')
    c.add_argument('--contract', type=Path, metavar='合同文件', help='指定验收依据（合同 .docx 的工程量清单，或报价、采购 .xlsx）')
    c.add_argument('--batch-name', metavar='批次名', help='仅验收指定批次')
    c.add_argument('--device', action='append', metavar='设备编号', help='仅验收指定设备（可重复）')
    c.add_argument('--template', type=Path, metavar='模板文件', help='指定验收单模板（前 20 行有清单字段表头）')
    c.add_argument('--confirm-date', metavar='YYYY-MM-DD', type=_iso, help='登记实际签收日期（只在确已签收时用）')
    c.add_argument('--pending', action='store_true', help='仅验收尚未验收的设备')
    c.words('--style', words=ACCEPT_STYLE, metavar='验收类型', default='安装', help='指定验收单类型（默认安装）')
    c.add_argument('-o', '--output', type=Path, metavar='文件', help='指定验收单路径（不覆盖已有文件）')
    c.add_argument('--note', metavar='说明', help='写进变更记录的说明')
    use(c)
    c = cmd('service', write)
    c.add_argument('项目', help='项目目录或名称')
    c.add_argument('设备', help=cmds.xl.DEVICE_KEY_HELP)
    c.words('动作', words=SERVICE_ACTION, metavar='动作', help='要登记的维护')
    c.add_argument('--replacement', metavar='新设备编号', help='更换：已登记的新设备')
    c.add_argument('--set', action='append', metavar='字段=值', help='更换：新设备的标识和字段（未登记时）').fields = FIELD
    c.words('--old-state', words=OLD_STATE, metavar='状态', help='更换：旧设备换下后的运行状态（默认停用）')
    c.add_argument('--date', metavar='YYYY-MM-DD', help='发生日期（默认今天）')
    c.add_argument('--note', metavar='说明', help='原因或说明（质保可写到期日）')
    use(c)
    c = cmd('backup', write)
    c.add_argument('项目', help='项目目录或名称')
    c.words('动作', words=BACKUP_ACTION, metavar='动作', nargs='?', default='清单', help='要做的事（默认 清单）')
    c.add_argument('设备', nargs='?', help='config、versions、access 的设备（永久设备编号或标识）')
    c.add_argument('--list', dest='list_backups', action='store_true', help='清单：列出已有备份')
    c.add_argument('--restore', metavar='备份', help='清单：从备份恢复（文件名或路径；恢复本身也能撤销）')
    c.add_argument('--file', metavar='引用', help='config：加密配置文件（vault:名称，或加密文件路径；原件不动）')
    c.words('--encryption', words=lb.ENCRYPTION, metavar='方式', help='config：文件的加密方式（vault: 引用默认 vault）')
    c.add_argument('--version', metavar='版本', help='config：版本名（默认 v1、v2…）')
    c.add_argument('--date', metavar='YYYY-MM-DD', help='config：备份日期（默认今天）')
    c.words('--protocol', words=lb.PROTOCOLS, metavar='协议', help='access：管理协议')
    c.add_argument('--port', metavar='端口', help='access：管理端口')
    c.add_argument('--account', metavar='账号', help='access：管理账号（只写账号名，不写密码）')
    c.add_argument('--credential', metavar='vault:名称', help='access：凭据引用（密码放 vault）')
    c.add_argument('--note', metavar='说明', help='写进变更记录的说明')
    use(c)
    c = cmd('check')
    c.add_argument('projects', metavar='项目', nargs='*', help='要检查的项目（默认全部）')
    c.add_argument('--rebuild', action='store_true', help='删掉索引后按清单重建')
    c = cmd('ledger', write)
    c.words('动作', words=LEDGER_ACTION, metavar='动作', nargs='?', default='export', help='要做的事（默认 export）')
    c.add_argument('--company', metavar='公司', help='只处理这家公司')
    c.add_argument('-o', '--output', type=Path, metavar='文件', help='export 的输出文件（默认放到输出目录）')
    c = cmd('adopt', write)
    c.add_argument('projects', metavar='项目', nargs='*', help='要接管的项目（省略时只列出待接管的）')
    c.add_argument('--all', action='store_true', help='接管全部项目')
    c.add_argument('--use', type=Path, metavar='清单', help='项目里有多份有效清单时指定用哪份')
    c.add_argument('--pending', type=Path, metavar='待确认清单', help='同时接管旧流程的待确认清单（只取标了确认的行）')
    c.add_argument('--from-ledger', action='store_true', help='同时把公司台账里本项目的设备拆进清单')
    c = cmd('config', write)
    c.add_argument('目录', nargs='?', help='项目目录（省略时为全局规则）')
    c.add_argument('--company', action='store_true', help='将规则应用于项目所属公司')
    c.add_argument('--set', action='append', metavar='键=值', help='设置规则（可重复，值留空为移除）').keys = {**rules.SETTINGS, **rules.PREFIXES}
    c = cmd('history')
    c.add_argument('项目', nargs='?', help='仅列出与该项目或文件有关的操作')
    c.add_argument('--limit', type=int, default=20, metavar='条数', help='最多显示的条数（默认 20）')
    c.add_argument('--steps', action='store_true', help='列出每一步改动')
    c = cmd('undo', write)
    c.add_argument('编号', nargs='?', help='历史编号（默认最近一次可撤销的）')
    usage.register(sub, [common])
    return top


def _iso(value: str) -> str:
    from datetime import date

    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(f'日期「{value}」无效，请按 YYYY-MM-DD 输入，例如 2026-12-20')


def translate(argv: list[str]) -> list[str]:
    """desk 时期的写法 → 正式命令。"""
    if not argv:
        return argv
    head, rest = argv[0], argv[1:]
    if len(argv) == 1 and not head.startswith('-') and head not in COMMANDS and head not in LEGACY and head != 'change' \
            and Path(head).expanduser().is_dir():
        return ['list', '--files', head]
    if head in ('scan', '读照片') and any(x.partition('=')[0] == '--device' for x in rest):
        raise DeviceError('scan 读取整批照片。修改单台请用 device edit <照片目录> --device <编号> --set 安装位置=展厅\n'
                          '先填照片目录，在 --device 后按 Tab 选择设备。')
    if head in ('change', '变更'):
        values = {'--location', '--replacement', '--note', '--root', '--use', '--date'}
        plain, skip = [], False
        for x in rest:
            if skip:
                skip = False
                continue
            if x in values:
                skip = True
            elif not x.startswith('-'):
                plain.append(x)
        op = plain[2] if len(plain) > 2 else ''
        return ['install' if op in ('移机', '拆除') else 'service', *rest]
    if head in LEGACY:
        return [*LEGACY[head], *rest]
    return argv


def run_json(a) -> int:
    """标准输出只留 JSON，过程说明改到标准错误；命令没有 JSON 结果时照旧输出文字。"""
    said, ui.documents = io.StringIO(), []
    try:
        with contextlib.redirect_stdout(said):
            return a.run(a) or 0
    finally:
        found, ui.documents = ui.documents, None
        print(said.getvalue(), end='', file=sys.stderr if found else sys.stdout)
        for text in found:
            print(text)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ['daily']:
            from .daily import run
            return run()
        if argv[:1] == ['_tui']:
            from . import tui

            return tui.helper(argv[1:])
        if argv[:1] == ['_complete']:
            return describe.complete(argv[1:])
        if argv in (['--describe'], ['--describe-commands'], ['--print-completion'], ['--print-completion', 'zsh']):
            describe.emit(argv[0], parser())
            return 0
        argv = translate(argv)
        a = parser().parse_args(argv)
        for key, value in (('root', None), ('json', False), ('yes', False), ('dry_run', False)):
            if not hasattr(a, key):
                setattr(a, key, value)
        if a.command in usage.COMMANDS:
            return usage.render(a, describe.commands(parser()))
        index.preview = a.dry_run
        if a.command is None:
            now = home.status(a.root)
            if not a.json and ui.tty():
                print(usage.overview(), end="\n\n")
            ui.dump(now) if a.json else print(home.text(now))
            return 0
        return run_json(a) if a.json else a.run(a) or 0
    except DeviceError as e:
        if '--json' in argv:
            ui.dump({'错误': str(e)})
        else:
            print(f'✗ {e}', file=sys.stderr)
        return 2
    except OSError as e:
        print(f'✗ {e}', file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print('\n已取消', file=sys.stderr)
        return 130
    except BrokenPipeError:
        sys.stderr.close()
        return 141
