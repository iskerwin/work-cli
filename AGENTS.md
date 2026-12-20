# work-cli

- 每个工具都是独立的 uv 项目。保留各自的 pyproject.toml、uv.lock、.python-version、测试和使用说明。
- 跨工具只通过公开命令行或文件交接。单独安装时，其他工具缺失不得影响本工具的基本功能。
- 在受影响的工具目录运行 uv sync --frozen 和 uv run --frozen pytest。涉及联动时也测试对接的工具。
- 新增或移除工具时同步 tools.list、README.md 和 dotfiles 的命令目录。工具目录名与包名、主命令一致。
- 只提交代码、模板和合成测试数据。真实业务资料、密钥和本机配置留在仓库外。
