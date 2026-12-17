# project

管理客户项目的资料、进度和状态。独立工具，数据都在项目文件夹里的 `项目概览.md`，不依赖 desk。

> PATH 上的 `project` 目前还是 desk 的旧命令。试用新工具请从本仓库运行（下文的 `project` 都指 `uv run project`）；切换步骤见 [迁移方案](docs/迁移方案.md)。

```sh
uv sync
uv run project config --set 根目录=<放各公司文件夹的目录>
uv run project            # 选择界面
```

目录约定：`<根目录>/<公司>/01_客户项目/<城市_项目名>/`。

## 命令

| 命令 | 用途 |
|---|---|
| `list` | 列出和筛选；`--export` 导出汇总，`--ledger` 更新公司台账（写成新版） |
| `show` | 资料、进度和待处理事项 |
| `new` | 新建；每次选 `--mode 简单\|标准\|跳过` |
| `adopt` | 列出并接管已有文件夹；`--organize` 另外整理旧阶段子目录 |
| `edit` | 改字段、状态、资料要求；改名时一起改文件夹、文件名前缀和链接 |
| `check` | 缺失、逾期、临近、偏差、待登记、待确认、失效链接、长期未跟进 |
| `add` | 归档文件（旧版入 `历史版本/`），`--doc <模板>` 制作文档草稿，登记设备，记备注 |
| `progress` | 节点或完整任务；导出 Excel，回填时先比较、冲突逐项选 |
| `open` | 打开项目，或 `--tool doc\|device\|tidy -- …` 在项目里运行外部命令 |
| `config` | 配置；`--upgrade` 比较和升级资料模板 |
| `history` `undo` | 操作历史和指定撤销 |

会改文件的命令都先列预览。终端里会询问；脚本和 AI 用 `--yes` 执行、`--dry-run` 只看、`--json` 取结构化结果。

退出码：0 完成，1 有待处理事项或冲突，2 出错，3 仅预览没有执行，130 取消。

简单模式只记录资料，列表里显示「简单」，不要求类别和业务状态。「进行中」是跟进中、待实施、实施中和待验收的标准项目；已暂停的只在「全部」里，或按状态筛选。

## 制作文档

```sh
project add <项目> --doc 购销合同 --fill 税率=13%     # 带入客户、名称、金额、日期和设备
project add <项目> --doc 购销合同 --fill 甲方名称=     # 这一个空不带入
project add <项目> --doc 购销合同 --no-fields         # 都不带入
```

草稿在临时目录里由 `doc fill` 生成，再走普通归档，可以撤销。文件名带「草稿」，不算资料已具备；定稿后用 `add --as` 归档成正式文件。不能按数据填的模板用 `open <项目> --tool doc -- use <模板> <项目文件夹>` 复制空白的。

## 选择界面

命令能做的日常操作都在项目的操作菜单（`↵`）和「更多」（`^G`：新建、批量接管、检查、汇总、台账、模板、配置、历史和撤销）里。

`↵` 操作，`⇥` 切换视图，`^F` 筛选，`^E` 编辑概览，`^O` 打开文件夹，`^N` 新建，`^G` 更多，`^Z` 选一个操作撤销，`^R` 重新检查，`^/` 预览。没有 fzf 0.58 以上时自动用编号菜单。

## Tab 补全

`completions/_project` 给每个命令、选项和固定取值都带上说明，和 `-h` 同源。试用：

```zsh
fpath=(~/Developer/project/completions $fpath); autoload -Uz compinit; compinit
```

它按命令名 `project` 补全，切换入口前 PATH 上的 `project` 是旧命令，所以只在试用的终端里加载。改了命令或帮助后重新生成：`uv run project --print-completion > completions/_project`。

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
