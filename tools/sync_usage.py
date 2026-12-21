"""同步独立包所需的查询代码，并检查本地副本是否过期。"""
# @internal
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
source = (root / "tools/usage.py").read_bytes()
for path in root.glob("*/*/recipes.py"):
    target = path.with_name("usage.py")
    if "--check" in sys.argv:
        if target.read_bytes() != source:
            raise SystemExit(f"请同步 {target}")
    else:
        target.write_bytes(source)
