# doc

工作文档的模板、报价、合同、检查、定稿和档案。独立运行，不依赖 desk 或 doc 技能的脚本。

## 在当前目录处理

| 目标 | 先看 | 执行 |
| --- | --- | --- |
| 手填空白文档 | `doc list`、`doc show 报价单` | `doc new 报价单 --open` |
| 统一客户报价 | `doc format 报价单 客户清单.xlsx -n` | `doc format 报价单 客户清单.xlsx -o 成品/ -y` |
| 核对合同 | `doc extract 验收 合同.docx` | `doc extract 清单 合同.docx -o 核对.xlsx -y` |
| 准备验收 | `doc compare 合同.docx 实收.xlsx` | `doc format 验收单 合同.docx --attach 附件.xlsx -y` |
| 修改模板 | `doc template edit 报价单 --open` | 保存并关掉 Excel 后运行 `doc template check 报价单`、`doc template save 报价单` |

在类型、文件、工作表和输出路径处按 Tab。默认另存，新目录末尾写 /。用 `--sheet` 指定清单，`--map 单价=含税价` 明确列名。不会自动把进价当作报价。合同提取按表头和关键词识别，逐条核对原文和附件。扫描件、复杂排版可能漏项，实收、验收结果、签字和日期留给现场。差异退出码为 1。

本地新建和规范化依次选用指定样板、项目、客户、公司、个人默认和通用模板。修改样式时保留字段、明细列和公式。规范化会按数据重建明细与金额公式。用 `doc template history 报价单` 查版本、`doc template rollback 报价单 --version 1` 切换、`doc template reset 报价单` 停用。旧 Skill 下的公司样板保持原位，需使用时通过 `--template` 指定或另存为版本。

脚本或 AI 可用 `doc capabilities --json`、`doc show 验收单 --schema` 和 `doc doctor`。写入用 `-n --json` 核对，执行用 `-y --json`。对外发送前用 `doc check 文件 --outgoing` 并人工检查打印版。

```
uv sync
uv run doc            # 显示本地操作、当前设置和下一步，然后退出
uv run doc help 验收  # 按任务看步骤，也能搜关键词或命令名
uv run doc -h         # 命令按做事的顺序分组；每个命令、选项和固定词都有说明和示例
```

不在终端里运行 `doc`（脚本、管道）只显示根目录、档案数、待处理数和下一步，不写文件，也不列标题和客户；加 `--json` 输出 JSON。要模板清单用 `doc list`。

终端中的 `doc list` 按两字分类对齐模板名，窄屏自动减少列数。“报价采购”简写为“报价”，管道和 JSON 保留原分类名。`doc show 会议纪要` 逐项列出填写内容。需要模板和示例的完整路径时用 `doc show 会议纪要 --json`，没有示例时对应字段为空。

## 只用命令行

直接运行 `doc` 看常用操作，`doc help` 后按 Tab 选任务。用 `doc help 改价`、`doc help 对比`、`doc help 合并 PDF` 看步骤和结果，用 `doc help quote edit` 找子命令，再用 `doc quote edit -h` 看参数。查询只在本机读命令说明和模板定义，不调用模型，也不会执行示例。只有明确执行 `doc new --agent` 或 `doc ask` 并确认后才会启动模型。

在终端里试填一份会议纪要，不需要设置项目根目录。

```sh
doc fill 会议纪要
doc fill 会议纪要 纪要.docx --set 项目名称=示例大楼 --set 议题=验收安排 -n
doc fill 会议纪要 --example
```

`doc fill` 后按 Tab 只列支持数据填写的模板。Word 可直接用多个 `--set 字段=值`，先写模板名再在 `--set` 后按 Tab 选字段。引用有空格的值时用引号。用 `--example` 看 JSON 样例，按实际情况准备自己的数据文件后用 `--values 数据.json`。去掉 `-n` 并确认才会另存文件。会议纪要缺项时会列出字段，已生成的草稿仍可用 Word 补齐。没有自动编写会议内容或签字。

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
- `doc fill <模板>` 只列要填的内容，始终只读；写了输出和 `--values` 或 Word 的 `--set` 才生成，脚本里要加 `-y`。`restyle`、`form`、`convert 输入 输出` 和 `config backup` 在脚本里也要加 `-y`（以前不用）。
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
