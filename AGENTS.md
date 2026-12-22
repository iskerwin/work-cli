# work-cli

- 每个工具都是独立的 uv 项目。保留各自的 pyproject.toml、uv.lock、.python-version、测试和使用说明。
- 跨工具只通过公开命令行或文件交接。单独安装时，其他工具缺失不得影响本工具的基本功能。
- 在受影响的工具目录运行 uv sync --frozen 和 uv run --frozen pytest。涉及联动时也测试对接的工具。
- 新增或移除工具时同步 tools.list、README.md 和 dotfiles 的命令目录。工具目录名与包名、主命令一致。
- 只提交代码、模板和合成测试数据。真实业务资料、密钥和本机配置留在仓库外。
- 本地命令覆盖完整操作，AI 和其他工具按需调用。业务规则、模板和校验由所属工具维护，Skill 通过公开接口读取。
- 写入前的确认和退出码只用各包的 confirm.py（从 tools/confirm.py 同步），不在工具里另写。
- 命令目录和 zsh 补全的分组、参数写法、引号转义用各包的 catalog.py（从 tools/catalog.py 同步）；改了命令或说明后重新生成 completions/。
- 保持人和脚本的结果可核对。帮助与 Tab 共用参数描述，写入提供预览，自动化使用结构化结果。保留原件，明确列出冲突和待确认项。
