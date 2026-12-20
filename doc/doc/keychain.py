"""凭据只放 macOS 钥匙串。存的时候由系统的 security 自己问密码，不经过命令行参数，也不写进文件或历史。"""
from __future__ import annotations

import subprocess

from . import DocError

SERVICE = "doc"


def _name(name: str) -> str:
    if not name or name.startswith("-"):
        raise DocError("写凭据名称，如 PDF密码")
    return name


def store(name: str) -> None:
    if subprocess.run(["security", "add-generic-password", "-U", "-s", SERVICE, "-a", _name(name), "-w"], check=False).returncode:
        raise DocError("没有存进钥匙串")


def fetch(name: str) -> str:
    got = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", _name(name), "-w"], capture_output=True, text=True, check=False)
    if got.returncode:
        raise DocError(f"钥匙串里没有「{name}」，先运行 doc config secret set {name}")
    return got.stdout.rstrip("\n")


def exists(name: str) -> bool:
    return subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", _name(name)], capture_output=True, check=False).returncode == 0


def remove(name: str) -> None:
    if subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", _name(name)], capture_output=True, check=False).returncode:
        raise DocError(f"钥匙串里没有「{name}」")
