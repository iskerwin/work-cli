# work-cli

九个命令共享 Git 历史，各自维护 Python 版本、依赖、锁文件和测试。只安装需要的工具即可。

| 命令 | 用途 |
|---|---|
| [project](project/) | 管理项目资料、进度和交付 |
| [doc](doc/) | 做报价、合同和验收单 |
| [device](device/) | 登记设备、点位和维护记录 |
| [stock](stock/) | 管采购、库存和结算 |
| [reimb](reimb/) | 收票、配票、凑定额和归档 |
| [kb](kb/) | 搜索技术资料和产品档案 |
| [tidy](tidy/) | 整理、查找和去重文件 |
| [vault](vault/) | 在 macOS 加密映像中保管文件 |
| [deck](deck/) | 制作演示文稿、归档素材和构建课件 |

## 查用法

直接输入工具名看常用任务或现状。输入 `工具名 help` 查看任务，输入 `工具名 help 任务` 查看操作顺序和核对方法。命令、选项和业务对象用 Tab 补全。脚本用 `工具名 capabilities --json` 查看接口，用 `工具名 doctor` 检查本机环境。

## 安装

已部署 dotfiles 的机器可按需安装。每个命令使用所在目录的 `.python-version` 和 `uv.lock`，只安装运行依赖。

```zsh
net-with-proxy cz-repos sync work-cli/doc
doc -h
```

用 `net-with-proxy cz-repos sync work-cli` 安装全部。没有 dotfiles 时，在所需工具目录执行以下命令。

```sh
constraints=$(uv export --locked --no-default-groups --no-emit-project --no-hashes --no-header --no-annotate) &&
  printf '%s\n' "$constraints" | uv tool install --python "$(cat .python-version)" -c - -e .
```

用 `uv tool uninstall doc` 单独卸载。全量同步会重新装回清单内缺少的工具。可编辑安装随源码更新，依赖变化后重新同步。各工具通过命令行和文件交接，联动功能需要相应的命令已安装。

## 开发

七个工具的只读查询入口由 `tools/usage.py` 维护。各包的 `recipes.py` 描述业务步骤、核对方法和本机检查。九个工具的确认和退出码由 `tools/confirm.py` 维护，`tools/test_confirm.py` 是每个工具都带的同一份测试。命令目录（`--describe`、`--describe-commands`）和 zsh 补全的共用部分（按用途分组列命令、参数写法、引号转义）由 `tools/catalog.py` 维护，各工具的 `describe.py` 只写自己的任务、示例和候选词，`tools/test_catalog.py` 核对命令树、任务出处和补全文件。修改这些共用文件后运行 `uv run --no-project tools/sync_usage.py`，加 `--check` 检查副本。

退出码：0 完成或仅预览，1 有待处理事项（加 `-n` 时也一样），2 出错，3 没有执行（回答了不执行，或不在终端又没加 `-y`），130 取消。安装后的工具在本包内读取帮助，不要求同级仓库或其他工具。

```zsh
cd doc
net-with-proxy uv sync --frozen
uv run --frozen pytest -q
```

在对应的工具目录运行测试。CI 按变更目录选择工具，修改根目录配置或 `tools/` 会跑全部。CI 另在 Linux 上检查 `tools/` 里共用文件的副本，并用根目录的 `ruff.toml` 查未定义和未使用的名字，提交前可运行 `ruff check`。依赖本机 Vision 的用例列在各自的 tests/vision-local.txt，需在 Mac 上运行。旧迁移文档中的分仓登记步骤仅供回溯。原提交通过 Git subtree 保留，可用 `git log --full-history --no-merges -- doc/cli.py doc/doc/cli.py` 追溯文件。
