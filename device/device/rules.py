"""设置和规则：一份 JSON（DEVICE_CONFIG）。规则分全局、公司、项目三层，项目优先于公司，公司优先于全局。

  根目录          放各公司文件夹的目录（项目在 <根目录>/<公司>/01_客户项目/<项目>/）
  读图渠道        claude、codex 或 local（只做本地预检，不发送照片）
  模板            平台入库模板路径
  平台项目        平台里的所属项目（设备侧）
  默认品牌        铭牌上没有品牌时用
  位置.原名       水印位置改写（位置.天面=屋顶）
  型号.型号.字段  按型号补品牌、设备类型、设备模型（设备侧）、网络类型
"""
from __future__ import annotations

import json
from pathlib import Path

from . import DeviceError, paths

GLOBAL = "默认"
CHANNELS = {"claude": "Claude Code 命令行读图", "codex": "Codex 命令行读图", "local": "只做本地预检，不发送照片"}
SETTINGS = {"根目录": "公司文件夹所在的目录", "读图渠道": "默认读图渠道（claude、codex 或 local）", "模板": "平台入库模板路径",
            "平台项目": "平台里的所属项目（设备侧）", "默认品牌": "铭牌上没有品牌时填写的品牌"}
PREFIXES = {"位置.": "水印位置改写，如 位置.天面=屋顶", "型号.": "按型号补字段，如 型号.ZK-109C.品牌=智控"}
MODEL_FIELDS = ("品牌", "设备类型", "设备模型（设备侧）", "网络类型")


def load_raw() -> dict:
    path = paths.config_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise DeviceError(f"设置读不出：{path}（{e}）") from e
    if not isinstance(data, dict):
        raise DeviceError(f"设置最外层要是对象：{path}")
    return data


def scope_key(project: Path | None, company: bool = False) -> str:
    if project is None:
        return GLOBAL
    if company:
        owner = paths.company_of(project)
        if owner is None:
            raise DeviceError("公司规则要指定 01_客户项目 下的项目")
        return str(owner)
    return str(project)


def settings(project: Path | None = None) -> dict:
    """项目 > 公司 > 全局合并后的规则。"""
    raw = load_raw()
    result = dict(raw.get(GLOBAL, {}))
    if project is not None:
        if owner := paths.company_of(project):
            result.update(raw.get(str(owner), {}))
        result.update(raw.get(str(project), {}))
    return result


def root(given: str | None = None) -> Path | None:
    import os

    where = given or os.environ.get("DEVICE_ROOT") or load_raw().get(GLOBAL, {}).get("根目录")
    return Path(where).expanduser().resolve() if where else None


def check(key: str, value: str) -> str:
    """校验一条规则，返回要存的值（路径展开成绝对路径）。"""
    if not (key in SETTINGS or key.startswith(tuple(PREFIXES))):
        raise DeviceError("规则写成 键=值，键可选：" + "、".join([*SETTINGS, "位置.原名", "型号.型号名.字段"]))
    if key.startswith("型号.") and key.rsplit(".", 1)[-1] not in MODEL_FIELDS:
        raise DeviceError(f"型号规则的字段只能是 {'、'.join(MODEL_FIELDS)}")
    if key == "读图渠道" and value and value not in CHANNELS:
        raise DeviceError(f"读图渠道只能是 {'、'.join(CHANNELS)}")
    if key in ("根目录", "模板") and value:
        value = str(Path(value).expanduser().resolve())
    return value


def updated(scope: str, pairs: list[tuple[str, str]]) -> tuple[dict, dict]:
    """(整份新设置, 这一层的新规则)；空值移除规则。"""
    raw = load_raw()
    layer = dict(raw.get(scope, {}))
    for key, value in pairs:
        value = check(key, value)
        if value:
            layer[key] = value
        else:
            layer.pop(key, None)
    if layer:
        raw[scope] = layer
    else:
        raw.pop(scope, None)
    return raw, layer
