# doc

工作文档的模板、报价、合同、检查、定稿和档案。独立运行，不依赖 desk 或 doc 技能的脚本。

```
uv sync
uv run doc            # 选择界面（fzf，没有时用编号菜单），顶部是现状和下一步
uv run doc -h         # 命令按做事的顺序分组；每个命令、选项和固定词都有说明和示例
```

不在终端里运行 `doc`（脚本、管道）只显示根目录、档案数、待处理数和下一步，不写文件，也不列标题和客户；加 `--json` 输出 JSON。要模板清单用 `doc list`。

## 一份报价到合同

```
doc config set 根目录=~/Work -y
doc config base init -y
doc config base add 客户 名称=示例物业有限公司 -y
doc quote new 监控报价 --project 滨江大楼 --customer 示例物业 --item 名称=网线,单位=米,数量=380,进价=2,进项税率=13% -y
doc quote show BJ-202612-001                       # 明细、成本、毛利、底价
doc quote edit BJ-202612-001 --set 目标总价=860 -y
doc finalize BJ-202612-001 -y                      # Excel + PDF，不会发送
doc contract new 设备购销 --quote BJ-202612-001 -y
doc contract edit HT-202612-001 --fill "质保期=24 个月" -y
doc contract sign HT-202612-001 扫描件.pdf -y      # 人工确认签署
```

内部底价单在项目的 `内部资料/`，对外报价单在项目文件夹里，是两份独立的文件。两边都可以在 Excel 里改，改完 `doc quote sync <编号>` 合并；两边改了同一处就列出冲突，选好之前不写任何文件。

## 约定

- 会写文件的命令先列预览，再问 `[y/N]`：只有 `y`、`yes`、`是` 算同意，回车就是不做。`-n` 只看，不留下任何改动，返回 0；`-y` 跳过确认，该检查的照样检查；非交互（含 `--json`）又没有 `-y` 时不执行，返回 3。
- 退出码：0 完成或仅预览，1 有要处理的内容（如还有空没填，文件已生成），2 没做成，3 没有确认、没有执行，130 取消。
- 进档案库和项目的改动都能 `doc undo`，后面又改过的文件不会被覆盖。`fill`、`restyle`、`form`、`convert`、`config backup` 只另存新文件，不记历史，不要了直接删；`config secret` 和 `config restore` 不能撤销。
- 已有的文件不覆盖。例外：`form` 指明输出文件时可以重做，预览里会写「替换已有文件」。
- `doc fill <模板>` 只列要填的内容，始终只读；写了输出和 `--values` 才生成，脚本里要加 `-y`。`restyle`、`form`、`convert 输入 输出` 和 `config backup` 在脚本里也要加 `-y`（以前不用）。
- 只预览时不为生成 PDF、转换旧格式打开 Office。例外：`finalize` 的源文件是旧 .doc、.xls，或用了 `--sample` 时，要先用 Office 打开临时副本才能检查。
- 不发送文件，不加盖印章，不认定是否签署。打开 Claude 或 Codex 会把内容发给外部模型，要在终端里单独回答 `y`（`yes`、`是` 不算），没有 `-y` 可以代替。
- 金额用十进制计算：进价最多 4 位小数，单价不取整，行金额四舍五入到分。

## 数据位置

| 内容 | 位置 | 换位置 |
| --- | --- | --- |
| 档案库、私有模板、备份 | `~/.local/share/doc` | `DOC_HOME` |
| 操作历史 | `~/.local/state/doc` | `DOC_STATE`、`XDG_STATE_HOME` |
| 设置 | `~/.config/doc/config.toml` | `DOC_CONFIG` |
| 公司、客户、供应商、联系人 | `<根目录>/00_基础资料/` | `doc config set 基础资料目录=…` |
| 密码 | macOS 钥匙串 | |

`doc config backup -y` 备份档案库；原件和私有模板要另外备份。

## 开发

```
uv run pytest                                       # 不打开 Office
DOC_OFFICE_TESTS=1 uv run pytest tests/test_office.py   # 真的用 Word、Excel 和系统识别
uv run doc --print-completion zsh > completions/_doc    # 改了命令后重新生成
```

切换入口后用 `can --catalog` 刷新命令目录，再用 `can --check` 核对登记。

[设计](docs/设计.md) · [验收记录](docs/验收.md) · [切换步骤](docs/迁移方案.md)
