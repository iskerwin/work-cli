# tidy

整理文件：归位、命名、查找、查重。改动都先列预览再问，从不删除文件，每次都能撤销。

## 按任务操作

运行 `tidy help 归档` 看步骤和核对方法。也可查整理、查重。在 `tidy history ` 和 `tidy undo ` 后按 Tab 选操作编号。撤销前先加 `-n` 核对。

`tidy doctor` 查看本机条件，`tidy capabilities --json` 输出命令、参数、示例和任务步骤。

独立安装后直接运行 `tidy`。旧版切换说明见[迁移方案](docs/迁移方案.md)。

```sh
uv sync
uv run tidy            # 查看现状和下一步
uv run tidy sort -n    # 第一次用先看看有什么要归位
```

看现状只读 tidy 自己的记录，不翻资料目录。

## 命令

| 命令 | 做什么 |
|---|---|
| `tidy sort` | 整理下载、桌面和根目录散落的文件。`--only 编号` 只做其中几项，`--new` 重新分析，`--full` 看全部文件，`--quarantine` 连清理建议一起做 |
| `tidy rename` | 按命名规则改名，旧版收进 `旧版本/`。`--root work=…`、`documents=…`、`custom=…` 指定目录 |
| `tidy archive <文件> --to <目录>` | 把一个指明的文件移到已有目录。`--new-version` 让它成为新版本 |
| `tidy health` | 查看磁盘、备份和散落文件，和上次每周体检比较 |
| `tidy check` | 核对目录和 AGENTS.md 表格，不改文件 |
| `tidy models` | 查看可指定的模型渠道，发送前另行确认 |
| `tidy ask` | 回答待定问题：`tidy ask 3 place`、`tidy ask 3 keep`、`tidy ask 3 --to 目录` |
| `tidy find 词…` | 按名字找文件。`--type 表格`、`--since 7d`、`--open`、`--reveal`、`--index 编号` |
| `tidy dupes` | 按内容查重，只看不动。`--quarantine 文件` 收走指明的一份 |
| `tidy keep <文件>` | 固定名字或位置，整理时跳过。`--remove` 取消固定，不写文件则列出 |
| `tidy rules` | 查看学到的规则。`--remove 编号` 删除一条，不能撤销 |
| `tidy history`、`tidy undo` | 查看和撤销。之后改过的文件、里面有新增或改动的目录留着不动，处理好再撤销一次 |

会改东西的命令都先列预览再问，包括 `keep` 和 `rules --remove`。`-n` 仅预览，`-y` 跳过确认（该核对的照样核对），`--json` 输出 JSON、不提问。脚本里用 `keep`、`rules --remove` 要加 `-y`，以前不用。

退出码：0 完成或仅预览，1 有没做成的（`find` 是没找到），2 出错，3 没有执行（不在终端又没加 `-y`，或回答了不执行），130 取消（^C）。

例外：

- `sort`、`rename` 加 `-n` 不动资料，但会更新 tidy 自己的记录（方案编号、待定问题、上次清点，和认出的手动改名）：`--only 编号` 要用到。
- 定时任务用的 `tidy daily` 不加 `-y` 就是预览，返回 0；`tidy weekly` 只出建议，从不移动文件。
- `--model` 要亲手输入「发送」，`-y` 不能代替。

## 范围

`work`（iCloud 的 Work）、`documents`、`downloads`、`desktop`，用 `--scope` 选，也可以写一个完整路径；`find` 默认只找 Work。环境变量 `TIDY_WORK` 可以换 Work 的位置。

## 什么会自动移动，什么会先问

`sort` 的方案里只有两类移动：截图按月放进截图目录，和你确认过的规则。其余都进 `tidy ask`：像某个项目的资料、Windows 安装包、牵涉几家公司、疑似放错公司、目标已有同名文件。

清理建议（下载残留、空文件和空文件夹、已解压的压缩包、Mac 安装包、收件箱里的重复文件）平时只列出来。`-y` 不包括它们，要加 `--quarantine`，文件移到 `~/.local/state/tidy-cli/quarantine`，不进废纸篓，可以撤销。动手前会重新核实依据：要留下的那份变了、不在了，或也在这次要移走的里面，就不动。隔离区不会自动清空。

同一类文件归位三次以后，`tidy ask` 会问要不要定成规则，同意才生效。

## 不动的东西

- 软件包里面、代码目录、隐藏文件、iCloud 还没下载的、软链接、已锁定的文件
- 名字像密码或密钥的（用 `vault`）、报销目录（用 `reimb`）、项目库 `00_…项目库`（用 `kb`）、项目概览（用 `project`）
- 设置里写明 `skip` 的目录

这些看整条路径，不只看文件自己：文件或指定的目录只要有一级上层属于它们，就拒绝。`find` 只读，不受此限。

`rename` 还会跳过：被 Markdown、网页、Office 文件引用的，已签的和客户项目里的合同报价，`.dwg`、`.md`、`.txt` 等类型，你手动改的名字。

## 归档和移动的分别

`archive` 只移动一个文件，不登记业务数据：项目资料和版本用 `project add`，笔记用 `kb add`，发票用 `reimb collect`。别的工具可以这样调用：

```sh
tidy archive <文件> --to <目录> -n --json   # 预览
tidy archive <文件> --to <目录> -y --json   # 执行，返回「操作」编号
```

换公司、换项目或换范围要加 `--cross`；同名不同内容不覆盖；内容相同则拒绝。

## 用模型

默认不用。`tidy sort --model codex|claude|ollama` 会先显示要发的全文，在终端里亲手输入「发送」才发，`-y` 不能代替。只发文件名和目录名，名字敏感的不发。模型只能从给出的目录里选，结果仍是待定问题。

## 设置

`~/.config/tidy-cli/config.toml`，没有就用自带的 [default.toml](tidy/default.toml)：

```toml
[scope.work]
path = "icloud:Work"

[scope.素材]
path = "home:素材"

[jobs]
owner = "tidy"      # 默认启用，off 停用定时任务

[ollama]
model = "qwen3:8b"
```

## 开发

```sh
uv run pytest
uv run tidy --print-completion > completions/_tidy   # 改了命令后
```

设计见 [设计](docs/设计.md)，测试情况见 [验收](docs/验收.md)。
