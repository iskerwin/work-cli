# device

智慧消防及弱电智能化设备管理：从安装照片到平台入库、点位、验收、维护和公司台账。独立于 desk，只用公开命令行与其他工具交接。

- 项目设备清单 Excel（`项目设备清单.xlsx`）是权威数据，可以直接在 Excel 里改；SQLite 索引可随时删除重建。
- 每台设备有永久编号（`SB-` 开头），同时认 IMEI、SN、资产编号、MAC、条码；标识互相矛盾时不合并。
- 会改文件的命令先预览：终端里问一句，`-y` 直接执行，`-n` 只看。每次执行记入历史，可指定撤销（之后有人动过同一文件时先挡住）。

## 安装与运行

```sh
uv sync --offline --frozen      # 依赖已在 uv.lock
uv run --offline --frozen device -h
uv run --offline --frozen pytest
```

安装后直接运行 `device`（切换步骤见 `docs/迁移方案.md`）。不带参数在终端运行 `device` 进入选择界面（有 zsh 和 fzf 0.58+ 用 fzf，外观来自 zsh-ui，没装时用自带的 `ui-fallback.zsh`；否则是编号菜单）。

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

desk 时期的 `batch import collect split change points status` 和中文别名照常可用，换成上面的命令执行。

## 环境变量

`DEVICE_ROOT`（公司文件夹所在目录）、`DEVICE_CONFIG`、`DEVICE_STATE`（历史和索引）、`DEVICE_OUTPUT`（汇总等输出）、`DEVICE_VISION_CMD`（自定义读图命令，测试用它接模拟服务）、`DEVICE_OCR_CACHE`（本地识别缓存，默认系统临时目录）。

## 文档

- `docs/设计.md`：数据模型、状态、照片归组、识别、撤销和冲突、与其他工具的边界
- `docs/迁移方案.md`：旧命令对照、迁移步骤、验收门槛、有意的差异和未完成事项
- `completions/_device`：zsh 补全，由 `device --print-completion` 生成
