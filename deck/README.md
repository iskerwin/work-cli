# deck

独立制作 PPT、归档演示文稿和构建交互课件。使用 `net-with-proxy cz-repos sync work-cli/deck` 安装。

## 按任务操作

运行 `deck help 新建` 看步骤和核对方法。也可查归档、课件、撤销。用 `deck new --from 模板.pptx -o 汇报.pptx -n` 预览本机复制。复制保留原稿的内容和备注。用 `deck undo ` 加 Tab 选归档编号。

会改文件的命令先预览再确认：`-n` 仅预览，`-y` 跳过确认，不在终端又没加 `-y` 时不执行。退出码：0 完成或仅预览，1 有跳过的文件，2 出错，3 没有执行，130 取消。

`deck doctor` 查看本机条件，`deck capabilities --json` 输出命令、参数、示例和任务步骤。

- `deck new codex 需求` 启动 ai-ppt。
- `deck harvest 任务目录 --to 成品目录 --model none -n` 预览收集清单，不调用模型。默认跳过模型。只有显式指定模型并确认执行后才起草。实际归档需确认，保留源文件。
- `deck history` 查看归档，`deck undo 编号` 确认后撤销。拆分前的记录用 `tidy history --legacy`。
- `deck build 课程名 -n` 预览，核对后用 `-y` 使用 ~/Developer/immersive-decks 生成课件。
