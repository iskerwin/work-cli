"""映像和挂载点在哪里。只有路径，没有任何口令设置。"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

from . import VaultError

KEYS = {"image": "加密映像的路径", "mount": "vault open 使用的挂载点"}


def file() -> Path:
    return Path(os.environ.get("VAULT_CONFIG") or Path.home() / ".config/vault/config.toml")


def state() -> Path:
    return Path(os.environ.get("VAULT_STATE") or Path.home() / ".local/state/vault")


def _read() -> dict[str, str]:
    try:
        data = tomllib.loads(file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise VaultError(f"配置读不出：{file()}（{type(e).__name__}）") from None
    if bad := [k for k, v in data.items() if k not in KEYS or not isinstance(v, str) or not v]:
        raise VaultError(f"配置 {file()} 只能写 {'、'.join(KEYS)} 两个路径，请去掉：{'、'.join(bad)}")
    return data


def image(given: str | None = None) -> Path:
    """--image，其次 VAULT_IMAGE、配置文件，最后是原来的位置。"""
    return Path(given or os.environ.get("VAULT_IMAGE") or _read().get("image") or "~/Documents/密钥｜Vault.dmg").expanduser()


def mount() -> Path:
    return Path(os.environ.get("VAULT_MOUNT") or _read().get("mount") or "/Volumes/Vault").expanduser()
