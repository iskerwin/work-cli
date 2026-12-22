"""每个有 describe.py 的工具都带的同一份测试：命令目录和补全文件按 catalog.py 的约定。
由 tools/sync_usage.py 从 tools/test_catalog.py 同步，不要在工具里改。"""
# @internal
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT.name


def run(flag: str) -> str:
    """在空的主目录里运行，不读本机的配置和自己的模板。"""
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "HOME": home, "XDG_CONFIG_HOME": f"{home}/.config", "XDG_STATE_HOME": f"{home}/.local/state", "XDG_DATA_HOME": f"{home}/.local/share"}
        return subprocess.run([sys.executable, "-m", TOOL, flag], capture_output=True, text=True, cwd=ROOT, env=env, check=True).stdout


def test_completion_file_is_generated():
    """completions/_工具 和 --print-completion 一致：改了命令或说明要重新生成。"""
    assert (ROOT / "completions" / f"_{TOOL}").read_text(encoding="utf-8") == run("--print-completion")


def test_command_tree_is_complete():
    tree = json.loads(run("--describe-commands"))
    nodes = {n["path"]: n for n in tree["commands"]}
    assert tree["version"] == 1 and len(nodes) == len(tree["commands"]) and tree["commands"][0]["path"] == TOOL
    for n in tree["commands"]:
        assert n["path"] == TOOL or n["parent"] in nodes, n["path"]
        assert n["usage"].startswith(n["path"]) and n["desc"] and n["help"], n["path"]
        assert n["effect"] and isinstance(n["undo"], bool) and isinstance(n["examples"], list), n["path"]
        assert all(set(o) == {"flag", "value", "required", "type", "default", "choices", "desc"} for o in n["options"]), n["path"]


def test_tasks_point_at_their_line():
    """--describe 每条都记下写着它的那一行，can 用它找到出处。"""
    for line in run("--describe").splitlines():
        task = json.loads(line)
        where, _, n = task["source"].rpartition(":")
        text = Path(where.replace("~", str(Path.home()), 1) if where.startswith("~/") else where).read_text(encoding="utf-8").splitlines()[int(n) - 1]
        assert json.dumps(task.get("run") or task.get("job"), ensure_ascii=False) in text, task
