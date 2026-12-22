"""把 tools/ 里共用的代码同步到各工具包，加 --check 只检查副本是否过期。

usage.py 给有 recipes.py 的包（只读查询入口）；confirm.py 和它的测试 test_confirm.py 给 tools.list 里的每个工具（确认和退出码）；
catalog.py 和它的测试 test_catalog.py 给有 describe.py 的包（命令目录和 zsh 补全零件）。"""
# @internal
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
tools = (root / "tools.list").read_text(encoding="utf-8").split()
copies = {"usage.py": [p.with_name("usage.py") for p in root.glob("*/*/recipes.py")],
          "confirm.py": [root / t / t / "confirm.py" for t in tools],
          "test_confirm.py": [root / t / "tests" / "test_confirm.py" for t in tools],
          "catalog.py": [p.with_name("catalog.py") for p in root.glob("*/*/describe.py")],
          "test_catalog.py": [p.parents[1] / "tests" / "test_catalog.py" for p in root.glob("*/*/describe.py")]}
stale = []
for name, targets in copies.items():
    source = (root / "tools" / name).read_bytes()
    for target in targets:
        if "--check" in sys.argv:
            if not target.is_file() or target.read_bytes() != source:
                stale.append(target.relative_to(root))
        else:
            target.write_bytes(source)
if stale:
    raise SystemExit("请运行 uv run --no-project tools/sync_usage.py 同步：" + "、".join(map(str, stale)))
