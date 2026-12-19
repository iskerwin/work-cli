# doc

工作文档的模板、报价、合同、检查、定稿和档案。独立运行，不依赖 desk 或 doc 技能的脚本。

```
uv sync
uv run doc            # 选择界面（fzf，没有时用编号菜单）
uv run doc -h         # 每个命令、选项和固定词都有说明
```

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

- 会改文件的命令先列预览，确认后才执行；非交互时加 `-y`，`-n` 只看。都能 `doc undo`，后面又改过的文件不会被覆盖。
- 退出码：0 完成，1 有要处理的内容，2 没做成，3 只预览、没有执行。
- 不发送文件，不加盖印章，不认定是否签署。打开 Claude 或 Codex 前要在终端里确认。
- 金额用十进制计算：进价最多 4 位小数，单价不取整，行金额四舍五入到分。

## 数据位置

| 内容 | 位置 | 换位置 |
| --- | --- | --- |
| 档案库、私有模板、备份 | `~/.local/share/doc` | `DOC_HOME` |
| 操作历史 | `~/.local/state/doc` | `DOC_STATE`、`XDG_STATE_HOME` |
| 设置 | `~/.config/doc/config.toml` | `DOC_CONFIG` |
| 公司、客户、供应商、联系人 | `<根目录>/00_基础资料/` | `doc config set 基础资料目录=…` |
| 密码 | macOS 钥匙串 | |

`doc config backup` 备份档案库；原件和私有模板要另外备份。

## 开发

```
uv run pytest                                       # 不打开 Office
DOC_OFFICE_TESTS=1 uv run pytest tests/test_office.py   # 真的用 Word、Excel 和系统识别
uv run doc --print-completion > completions/_doc    # 改了命令后重新生成
```

在这个仓库里运行 `can` 前，先去掉 PATH 里的 `.venv/bin`，或设 `XDG_CACHE_HOME`，否则它的默认缓存会记成新版命令。

[设计](docs/设计.md) · [验收记录](docs/验收.md) · [切换步骤](docs/迁移方案.md)
