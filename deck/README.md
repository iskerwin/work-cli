# deck

独立制作 PPT、归档演示文稿和构建交互课件。使用 `net-with-proxy cz-repos sync work-cli/deck` 安装。

- `deck new` 在 PPT 工作区启动 ai-ppt。
- `deck harvest 任务目录 --to 成品目录 --model none -n` 预览收集清单，不调用模型。省略 --model 时会把讲稿和资料文字交给配置的模型生成草稿。实际归档需确认，保留源文件。
- `deck history` 查看归档，`deck undo 编号` 确认后撤销。拆分前的记录用 `tidy history --legacy`。
- `deck build 课程名` 使用 ~/Developer/immersive-decks 生成课件。
