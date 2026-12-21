"""每个工具都带的同一份测试：确认和退出码按 confirm.py 的约定。由 tools/sync_usage.py 从 tools/test_confirm.py 同步，不要在工具里改。用 capfd：有的工具 conftest 自动用了它，不能再用 capsys。"""
# @internal
import builtins
import importlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOL = Path(__file__).resolve().parents[1].name
confirm = importlib.import_module(f"{TOOL}.confirm")


def args(**kw):
    return SimpleNamespace(**{"dry_run": False, "yes": False, "json": False, **kw})


def test_codes_are_the_shared_ones():
    assert (confirm.DONE, confirm.PENDING, confirm.FAILED, confirm.NOT_RUN, confirm.CANCELLED) == (0, 1, 2, 3, 130)


@pytest.mark.parametrize("kw, terminal, said, go, code, shown", [
    ({"dry_run": True}, True, None, False, 0, confirm.PREVIEW),
    ({"dry_run": True, "yes": True}, True, None, False, 0, confirm.PREVIEW),  # -n 优先于 -y
    ({"yes": True}, False, None, True, None, ""),
    ({"json": True}, True, None, False, 3, ""),  # --json 从不提问
    ({}, False, None, False, 3, confirm.NO_TERMINAL),
    ({}, True, "y", True, None, ""),
    ({}, True, "是", True, None, ""),
    ({}, True, "Yes", True, None, ""),
    ({}, True, "n", False, 3, confirm.DECLINED),
    ({}, True, "", False, 3, confirm.DECLINED),
])
def test_one_question_and_one_exit_code(monkeypatch, capfd, kw, terminal, said, go, code, shown):
    def answer(prompt=""):
        assert said is not None, "这里不该提问"
        assert prompt.endswith("？[y/N]：")
        return said
    monkeypatch.setattr(builtins, "input", answer)
    a = args(**kw)
    assert confirm.agree(a, "执行以上改动？", terminal) is go
    if code is not None:
        assert confirm.stopped(a) == code
    out = "".join(capfd.readouterr())
    assert (shown in out) if shown else ("没有执行" not in out and "仅预览" not in out)


@pytest.mark.parametrize("stop", [KeyboardInterrupt, EOFError])
def test_interrupt_is_left_to_main(monkeypatch, stop):
    """^C、^D 不算回答了不执行：交给 main 退出 130。"""
    monkeypatch.setattr(builtins, "input", lambda prompt="": (_ for _ in ()).throw(stop))
    with pytest.raises(stop):
        confirm.agree(args(), "执行以上改动？", True)


def test_preview_reports_what_waits():
    assert confirm.stopped(args(dry_run=True), pending=True) == confirm.PENDING
    assert confirm.stopped(args(), pending=True) == confirm.NOT_RUN


def test_the_tool_uses_the_shared_rules():
    """不再各写一份：退出码 3 只在 confirm.py 定义，也不用旧的提示语。"""
    package = Path(__file__).resolve().parents[1] / TOOL
    own = re.compile(r"NOT_RUN\s*=\s*\d|（只看，没执行）|没执行：不在终端里|已取消，没执行")
    found = [f"{p.relative_to(package)}:{n}" for p in sorted(package.rglob("*.py")) if p.name != "confirm.py"
             for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if own.search(line)]
    assert not found
