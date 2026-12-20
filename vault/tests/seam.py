"""测试专用：把随机口令经匿名管道交给 hdiutil，并且只看测试自己的映像。生产代码没有开关能做到这些，只能在进程里替换函数。"""
import contextlib
import os
import secrets
import subprocess
import sys
from pathlib import Path

TOKEN = secrets.token_hex(24)


@contextlib.contextmanager
def piped(token):
    r, w = os.pipe()
    os.write(w, token.encode() + b"\0")
    os.close(w)
    try:
        yield r
    finally:
        os.close(r)


def only_under(root):
    """hdiutil info 会列出用户自己挂着的映像；测试里一律不看。"""
    from vault import image

    real = image._info
    root = os.path.realpath(root)
    return lambda: [i for i in real() if i.get("image-path", "").startswith(root + "/")]


def double(path: Path, body: str) -> list[str]:
    """替身命令。"""
    path.write_text(f"#!{sys.executable}\nimport json, os, shutil, sys\nfrom pathlib import Path\nhere = Path(__file__).parent\n{body}\n")
    path.chmod(0o755)
    return [str(path)]


def child(root, *argv, **env):
    """另一个进程里的 vault，口令经继承的匿名管道传入。"""
    r, w = os.pipe()
    os.write(w, TOKEN.encode())
    os.close(w)
    p = subprocess.Popen([sys.executable, __file__, str(r), str(root), *map(str, argv)], pass_fds=[r], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ | env)
    os.close(r)
    return p


if __name__ == "__main__":
    fd, root, *argv = sys.argv[1:]
    token = os.read(int(fd), 999).decode()
    os.close(int(fd))
    import tempfile
    import time

    from vault import actions, cli, image, system, tree

    tempfile.tempdir = f"{root}/t"
    image._info = only_under(root)
    system.passphrase = lambda: piped(token)
    system.TRASH, system.OPEN, system.BRCTL = [f"{root}/bin/trash"], [f"{root}/bin/open"], [f"{root}/bin/brctl"]
    if spot := os.environ.get("TEST_PAUSE"):  # 在某一步停住，好让外面发信号
        where, name = {"copy": (tree, "compare"), "attach": (image, "enter"), "list": (actions, "names")}[spot]
        real = getattr(where, name)

        def paused(*a, **k):
            Path(root, "paused").touch()
            time.sleep(20)
            return real(*a, **k)

        setattr(where, name, paused)
    sys.exit(cli.main(argv))
