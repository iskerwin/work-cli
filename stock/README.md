# stock

采购、库存、结算和内部成本管理。多家公司共用一套物品库，个人在本机使用。独立的 uv 项目，只通过公开命令行和文件与 project、device、doc、reimb 交接。

## 按任务操作

运行 `stock help 建账` 看步骤和核对方法。也可查采购、库存。在物品、公司、位置、供应商或采购单参数处按 Tab。输入 `stock help inventory receive` 查看收货参数。

`stock doctor` 查看本机条件，`stock capabilities --json` 输出命令、参数、示例和任务步骤。

```sh
uv sync --offline --frozen
uv run --offline --frozen stock            # 查看现状和下一步
uv run --offline --frozen stock -h
uv run --offline --frozen pytest           # 只用临时目录和合成数据
```

在仓库目录内试用时，下文的 `stock` 都指 `uv run --offline --frozen stock`。上面的离线命令需要本机已缓存依赖。首次下载依赖请运行 `zsh -ic 'net-with-proxy uv sync --frozen' </dev/null`。

命令通过 `--describe` 和 `--describe-commands` 提供任务和参数说明。dotfiles 的 `catalog.toml` 已登记「采购库存」归属，本机正式安装为 uv 工具后，`can` 才会自动收录这些命令。

## 命令

| 命令 | 做什么 |
|---|---|
| `list` `show` | 列出物品、库存、采购单和资料；按单号、条码、序列号、批次或名称看详情 |
| `item` `supplier` | 物品（条码、包装换算、标签）和供应商档案 |
| `purchase` | 项目需求、计划、采购单、补单价、退换货、关闭 |
| `inventory` | 收货、期初、领用、消耗、退库、借还、调拨、在途、质检、报废、盘点、预留 |
| `settle` | 付款、抵扣、退款、发票、垫付报销 |
| `price` | 报价、比价、成本和报价测算、批次补价 |
| `scan` | 识别单据（待确认 → 入账）、扫码查找 |
| `report` | 提醒、分布、流水、项目成本、预算、对账等，可导出 Excel |
| `adopt` | 导入 Excel：物品、供应商、项目、期初、历史采购、采购、报价、需求、设备编号 |
| `config` `history` `undo` | 公司、位置、项目、设置、备份恢复；操作历史；冲销 |

不在终端里运行 `stock`（脚本、管道）只显示物品数、待处理数和下一步，不写文件，也不列物品、供应商和金额；加 `--json` 输出 JSON。完整用法用 `stock -h`。

写入都先预览，再问 `[y/N]`：只有 `y`、`yes`、`是` 算同意，回车就是不做。`-n` 仅预览，不留下改动，返回 0；`-y` 跳过确认，该检查的照样检查；非交互（含 `--json`）又没有 `-y` 时不执行，返回 3。`--json` 输出结构化结果。预览返回 `库版本`，执行时加 `--expect <版本>`，之后有人改过就停下。

退出码：0 完成或仅预览；1 冲突、重复或结果不完整；2 出错；3 没有确认，没有执行；130 取消。

几处要留意：

- `config backup`、`item label`、`inventory count --export`、`adopt --template` 也要确认，脚本里加 `-y`（以前不用）。它们只另存新文件，没有单据，不能 `undo`，不要了直接删。
- `list`、`report` 的 `--export` 和 `price calc --doc` 写明了新文件，为兼容已有脚本仍直接导出；`-n` 可以先看。都不覆盖已有文件。
- 每天第一次写入前的自动备份不问。
- `scan add --model claude|codex` 会把原件发给外部模型：要 `--allow-send`，或在终端里单独回答 `y`（`yes`、`是` 不算），`-y` 不代替。给了 `--allow-send` 又没有 `-y` 时，原件会发送、识别，只是不入库；`-n` 不发送。
- 本机识别图片第一次要编译识别程序，`-n` 时也会留下这份缓存。

## 例子

```sh
stock item add 网线 --set 单位=米,管理=分段 --pack 箱=305
stock purchase add 网线 5箱 --price 610 --supplier 某供应商 --fee 运费=60
stock inventory receive <采购单>
stock inventory issue 网线 380米 --project 滨江          # 剩 3×305 和一段 230
stock inventory return 网线 '20;10' --from <领用单>       # 两段余料，继承原批次
stock settle pay 6000 --order <单一> --order <单二>=3000
stock settle invoice <发票号> 10000 --order <单一> --order <单二> --order <单三>
stock price calc --project 滨江 --install '单位=50/台'               # 行合计到分，单价不取整
stock price calc --project 滨江 --rounding 元 --doc 底价.json       # 整元单价，再 doc fill 底价单 底价.xlsx --values 底价.json -y
```

## Tab 补全

```zsh
fpath=(~/Developer/work-cli/stock/completions $fpath); autoload -Uz compinit; compinit
```

改了命令后重新生成：`uv run stock --print-completion zsh > completions/_stock`（测试会核对）。

## 文件位置

| 内容 | 位置 | 环境变量 |
|---|---|---|
| 主库 | `~/.local/share/stock/stock.db`（拒绝放在 iCloud 等同步盘） | `STOCK_HOME` |
| 备份 | 主库旁的 `backup/`，每天第一次写入前自动一份，留 30 份 | 同上 |
| 本机编号、图片识别程序 | `~/.local/state/stock/` | `STOCK_STATE`、`STOCK_OCR_CACHE` |

其他环境变量：`STOCK_OPERATOR`（操作人）、`STOCK_LOCK_WAIT`（等锁秒数，默认 10）、`STOCK_VISION_CMD`（代替真实模型的命令，测试用）、`STOCK_TODAY`（测试用）。

业务规则、边界和没做的部分见 [设计](docs/设计.md)。
