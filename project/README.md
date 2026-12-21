# project

管理客户项目的资料、进度和状态。独立工具，数据都在项目文件夹里的 `项目概览.md`。

## 按任务操作

运行 `project help 立项` 看步骤和核对方法。也可查资料、进度。输入 `project show ` 后按 Tab 选项目。只记得名称的一部分时可以用 `project list 滨江`。

`project doctor` 查看本机条件，`project capabilities --json` 输出命令、参数、示例和任务步骤。

独立安装后直接运行 `project`。旧版切换说明见[迁移方案](docs/迁移方案.md)。

```sh
uv sync
uv run project config --set 根目录=<放各公司文件夹的目录>
uv run project            # 查看现状和下一步
```

目录约定：`<根目录>/<公司>/01_客户项目/<城市_项目名>/`。

## 命令

| 命令 | 用途 |
|---|---|
| `list` | 列出和筛选；`--export` 导出汇总，`--ledger` 更新公司台账（写成新版） |
| `show` | 选择项目，查看状态、缺件、资料和进度 |
| `new` | 新建；每次选 `--mode 简单\|标准\|跳过` |
| `adopt` | 列出并接管已有文件夹；`--organize` 另外整理旧阶段子目录 |
| `edit` | 改字段、状态、资料要求；改名时一起改文件夹、文件名前缀和链接 |
| `check` | 缺失、逾期、临近、偏差、待登记、待确认、失效链接、长期未跟进 |
| `add` | 归档文件（旧版入 `历史版本/`），`--doc <模板>` 制作文档草稿，登记设备，记备注 |
| `progress` | 节点或完整任务；导出 Excel，回填时先比较、冲突逐项选 |
| `open` | 打开项目，或 `--tool doc\|device\|tidy -- …` 在项目里运行外部命令 |
| `config` | 配置；`--upgrade` 比较和升级资料模板 |
| `history` `undo` | 操作历史和指定撤销 |

不带参数时只读上次检查的索引，显示现状和下一步。

会改文件的命令都先列预览，再问 `[y/N]`：

| | 执行 | 退出码 |
|---|---|---|
| `-n` | 不执行，什么都不写（历史和索引也不动）；和 `-y` 同时写时以 `-n` 为准 | 0 |
| `-y` | 不问，直接执行；所有检查照做 | 0 |
| 终端里回答 y、yes、是 | 执行 | 0 |
| 终端里回答其他 | 不执行 | 3 |
| 非交互或 `--json`，又没有 `-y` | 不执行 | 3 |
| 按 ^C | 不执行 | 130 |

退出码 1 是有待处理事项或冲突（`check`、`progress … import`，`-n` 时也一样），2 是出错。`--json` 取结构化结果，从不提问。

例外：`open` 打开文件夹不需要确认；`open --tool` 按原样运行外部命令，返回它的退出码，确认也由它负责，所以它的 `-n`、`-y` 写在 `--` 后面；写在 `--tool` 前面的 `-y` 只管之后刷新概览。

简单模式只记录资料，列表里显示「简单」，不要求类别和业务状态。「进行中」是跟进中、待实施、实施中和待验收的标准项目；已暂停的只在「全部」里，或按状态筛选。

## 制作文档

```sh
project add <项目> --doc 购销合同 --fill 税率=13%     # 带入客户、名称、金额、日期和设备
project add <项目> --doc 购销合同 --fill 甲方名称=     # 这一个空不带入
project add <项目> --doc 会议纪要 --fill 议题=验收安排 -n  # 预览项目名称和表单字段
project add <项目> --doc 购销合同 --no-fields         # 都不带入
```

预览只排出归档步骤，确认后才运行 `doc fill`（它支持 `-y` 时明确带上），在临时目录里生成，再走普通归档，可以撤销。文件名带「草稿」，不算资料已具备；定稿后用 `add --as` 归档成正式文件。不能按数据填的模板用 `open <项目> --tool doc -- use <模板> <项目文件夹>` 复制空白的。

## 项目详情

输入 `project show 滨江` 查看详情。未接管的项目可浏览文件，结构化详情和编辑需先接管。

详情和预览先列待处理事项，缺件按阶段合并。资料总数排除不适用项，当前必备只计已具备或待补充的必备资料。按需、可选和未到阶段的资料分开显示。要看逐项的阶段、要求和匹配文件，用 `project show 项目 --json`。

## Tab 补全

输入 `project show `（末尾留一个空格）按 Tab，从项目和公司列表选择。选中后只填入项目名，重名时填入「公司/项目名」。edit、add、progress、open、check、adopt、config 和 history 的项目参数也支持补全。`--company` 补全公司。候选从当前根目录读取，支持 `--root` 和 `PROJECT_ROOT`，不更新索引。

`completions/_project` 给每个命令、选项和固定取值都带上说明，和 `-h` 同源。试用：

```zsh
fpath=(~/Developer/work-cli/project/completions $fpath); autoload -Uz compinit; compinit
```

本机的 zsh 自动加载仓库里的补全。改了命令或帮助后重新生成：`uv run project --print-completion zsh > completions/_project`（`zsh` 可省略，输出一样）。

## 文件位置

| 内容 | 位置 | 环境变量 |
|---|---|---|
| 项目数据 | 项目文件夹的 `项目概览.md` | `PROJECT_ROOT` |
| 配置和模板 | `~/.config/project/config.yaml`（默认值在 `project/default.yaml`） | `PROJECT_CONFIG` |
| 操作历史、索引 | `~/.local/state/project/`（`index.sqlite` 可以随时删掉，`history/` 删掉就不能撤销） | `PROJECT_STATE` |

## 开发

```sh
uv run pytest
```

设计见 [docs/设计.md](docs/设计.md)。`project/ui-fallback.zsh` 是 zsh-ui 的原样副本，不要改。
