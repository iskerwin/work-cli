# device

定时入口 `device daily` 检查新安装照片，同一批只提醒一次，不运行识别。

## 按任务操作

运行 `device help 登记` 看步骤和核对方法。也可查入库、验收。在项目参数和设备参数处按 Tab。项目名重名时选择完整路径。读取候选不会导入照片。

`device doctor` 查看本机条件，`device capabilities --json` 输出命令、参数、示例和任务步骤。

智慧消防及弱电智能化设备管理：从安装照片到平台入库、点位、验收、维护和公司台账。只用公开命令行与其他工具交接。

- 项目设备清单 Excel（`项目设备清单.xlsx`）是权威数据，可以直接在 Excel 里改；SQLite 索引可随时删除重建。
- 每台设备有永久编号（`SB-` 开头），同时认 IMEI、SN、资产编号、MAC、条码；标识互相矛盾时不合并。
- 会改文件的命令先预览，确认后执行（见「确认和退出码」）。每次执行记入历史，可指定撤销（之后有人动过同一文件时先挡住）。

## 安装与运行

```sh
uv sync --offline --frozen      # 依赖已在 uv.lock
uv run --offline --frozen device -h
uv run --offline --frozen pytest
```

安装后直接运行 `device` 查看现状和下一步。只读上次检查的索引，不扫描项目目录。

## 命令

| 命令 | 做什么 |
|---|---|
| `list` `show` | 列出、筛选设备（`--ident` 跨项目精确查 IMEI/SN/MAC），看详情、照片、点位和履历 |
| `add` `edit` | 登记设备、批量、材料、点位、合同项；改安装批次或清单里的字段、照片关联 |
| `scan` | 识别安装照片，写设备安装记录（先本地预检，发送前列出张数和渠道再确认） |
| `point` | 物理点位档案（可选） |
| `install` `service` | 安装、移机、拆除；维修、恢复、送修、回收、质保、报废、更换 |
| `platform export/import/points` | 生成入库表、按平台结果回填、消防主机点位表转平台导入表 |
| `accept` | 生成验收单（安装、材料、增项、核对）；`--confirm-date` 才登记已验收 |
| `backup` | 清单备份；网络设备的加密配置备份引用、管理协议和凭据引用 |
| `check` | 检查清单、跨项目冲突；`--rebuild` 重建索引 |
| `ledger` | 独立汇总、汇总进公司台账下一版、拆分台账 |
| `adopt` | 接管旧清单、安装记录、台账 |
| `config` `history` `undo` | 规则、操作历史、指定撤销 |

## 确认和退出码

| | 执行 | 退出码 |
|---|---|---|
| `-n` | 不执行，什么都不写（历史和索引也不动），不发送照片；和 `-y` 同时写时以 `-n` 为准 | 0 |
| `-y` | 不问，直接执行；所有检查照做 | 0 |
| 终端里回答 y、yes、是 | 执行 | 0 |
| 终端里回答其他 | 不执行 | 3 |
| 非交互或 `--json`，又没有 `-y` | 不执行 | 3 |
| 按 ^C | 不执行 | 130 |

退出码 1 是有冲突或待处理事项（`check`、`ledger collect`、`adopt`，`-n` 时也一样），2 是出错。`--json` 从不提问；有 JSON 结果时标准输出只有 JSON，过程说明在标准错误。

以前没有确认也退出 0，现在是 3，旧写法（`batch`、`import` 等）也一样。靠退出码判断的脚本：要执行就加 `-y`，只想看就加 `-n`。

例外：`scan -n` 会做本地识别，结果缓存在系统临时目录（`DEVICE_OCR_CACHE`），下次不用重读。`_tui`、`_complete` 是选择界面和补全内部用的，不是公开命令。

## 旧写法

desk 时期的 `batch import collect split change points status` 和中文别名照常可用，换成上面的命令执行。

## 环境变量

`DEVICE_ROOT`（公司文件夹所在目录）、`DEVICE_CONFIG`、`DEVICE_STATE`（历史和索引）、`DEVICE_OUTPUT`（汇总等输出）、`DEVICE_VISION_CMD`（自定义读图命令，测试用它接模拟服务）、`DEVICE_OCR_CACHE`（本地识别缓存，默认系统临时目录）。

## 文档

- `docs/设计.md`：数据模型、状态、照片归组、识别、撤销和冲突、与其他工具的边界
- `docs/迁移方案.md`：旧命令对照、迁移步骤、验收门槛、有意的差异和未完成事项
- `completions/_device`：zsh 补全，由 `device --print-completion zsh` 生成（`zsh` 可省略，输出一样）
