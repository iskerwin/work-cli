"""从技能带来的排版、检查脚本：原来的回归脚本照旧全过。"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
ROOT = HERE.parent


@pytest.mark.parametrize("name", ["checks", "forms", "templates"])
def test_engine(name):
    got = subprocess.run([sys.executable, HERE / "engine" / f"{name}.py"], cwd=ROOT, capture_output=True, text=True)
    assert got.returncode == 0, "\n".join(x for x in got.stdout.splitlines() if not x.startswith("ok")) + got.stderr


def test_nothing_depends_on_desk_or_the_skill():
    for f in (ROOT / "doc").rglob("*"):
        if f.suffix in (".py", ".zsh", ".sh", ".toml", ".swift"):
            text = f.read_text(encoding="utf-8")
            for bad in (".agents/skills", "AGENT_SKILLS", "from desk", "import desk", "desk."):
                assert bad not in text, f"{f}：{bad}"


def test_public_package_names_no_private_company():
    for f in [*(ROOT / "doc").rglob("*.*"), *(ROOT / "tests").rglob("*.py")]:
        if f.suffix in (".py", ".toml", ".json"):
            assert "中" + "健" not in f.read_text(encoding="utf-8"), f
