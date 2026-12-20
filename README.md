# work-cli

八个命令共享 Git 历史，各自维护 Python 版本、依赖、锁文件和测试。只安装需要的工具即可。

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

## 安装

已部署 dotfiles 的机器可用 `cz-repos sync work-cli/doc` 单装 doc，或用 `cz-repos sync work-cli` 安装全部。直接从本地安装时在仓库根目录执行以下命令。

```zsh
net-with-proxy uv tool install -e ./doc
doc -h
```

用 `uv tool uninstall doc` 单独卸载。全量同步会重新装回清单内缺少的工具。可编辑安装随源码更新，依赖变化后重新同步。各工具通过命令行和文件交接，联动功能需要相应的命令已安装。

## 开发

```zsh
cd doc
net-with-proxy uv sync --frozen
uv run --frozen pytest -q
```

在对应的工具目录运行测试。CI 按变更目录选择工具，修改根目录配置会跑全部。依赖本机 Vision 的用例列在各自的 tests/vision-local.txt，需在 Mac 上运行。旧迁移文档中的分仓登记步骤仅供回溯。原提交通过 Git subtree 保留，可用 `git log --full-history --no-merges -- doc/cli.py doc/doc/cli.py` 追溯文件。
