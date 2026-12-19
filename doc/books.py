"""共享基础资料：根目录/00_基础资料/ 里的四本 Excel 和品牌素材。编号永久不变，一个单位可以同时是客户和供应商，
在两本表里用同一个编号。文件里用到的资料在档案里另存快照，以后改了表也不影响旧文件。"""
from __future__ import annotations

import io
import re
import secrets
import zipfile
from pathlib import Path

import openpyxl

from . import DocError, config
from .config import Config
from .journal import Plan, file_hash

UNIT = {"编号": "永久编号，不要改", "名称": "全称，和营业执照一致", "简称": "常用叫法", "统一社会信用代码": "18 位", "地址": "注册或通讯地址", "电话": "单位电话",
        "开户银行": "开户行全称", "银行账号": "收款账号", "法定代表人": "姓名", "备注": "补充说明"}
PERSON = {"编号": "永久编号，不要改", "单位编号": "所属单位的编号", "单位": "单位名称", "姓名": "联系人姓名", "职务": "职务", "电话": "手机或座机", "邮箱": "电子邮箱", "备注": "补充说明"}
ROLE = {"公司": "我方公司", "客户": "采购我方产品或服务的单位", "供应商": "向我方供货或分包的单位", "联系人": "单位里的人"}
FILES = {"公司": "公司资料.xlsx", "客户": "客户资料.xlsx", "供应商": "供应商资料.xlsx", "联系人": "联系人.xlsx"}
BRAND = "品牌素材"
SECRET = re.compile(r"密码|口令|密钥|token|password|secret", re.I)
# openpyxl 保存会丢的内容：有这些的工作簿不改写
LOST = re.compile(r"xl/(drawings/drawing|charts/|chartsheets/|media/|embeddings/|pivot|slicer|timeline|threadedComments|ctrlProps|activeX|vbaProject|externalLinks/|queryTables|connections|richData|model/)|customXml/item\d")
ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"


def fields(role: str) -> dict[str, str]:
    return PERSON if role == "联系人" else UNIT


def lossless(raw: bytes, name: str) -> None:
    """openpyxl 改写会丢图片、图表、透视表等，有就明确拒绝。"""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if bad := sorted({m[0].rstrip("/") for n in z.namelist() if (m := LOST.search(n))}):
            raise DocError(f"{name} 里有改写后会丢失的内容（{'、'.join(bad)}），没有改")


def path(cfg: Config, role: str) -> Path:
    if role not in FILES:
        raise DocError(f"没有「{role}」，可选：{'、'.join(FILES)}")
    return cfg.base / FILES[role]


def read(cfg: Config, role: str) -> list[dict]:
    f = path(cfg, role)
    if not f.is_file():
        return []
    try:
        ws = openpyxl.load_workbook(f, data_only=True).active
    except Exception as e:
        raise DocError(f"{f.name} 读不了：{e}") from None
    at, names = _head(ws, f.name, role)
    out = []
    for r in range(at + 1, ws.max_row + 1):
        row = {n: str(v).strip() if (v := ws.cell(r, c).value) is not None else "" for c, n in names.items()}
        if row.get("名称") or row.get("姓名"):
            out.append(row | {"行": r})
    return out


def _head(ws, name: str, role: str) -> tuple[int, dict[int, str]]:
    key = "姓名" if role == "联系人" else "名称"
    for r in range(1, 11):
        names = {c.column: str(c.value).strip() for c in ws[r] if c.value not in (None, "")}
        if key in names.values():
            if bad := [n for n in names.values() if SECRET.search(n)]:
                raise DocError(f"{name} 有「{'、'.join(bad)}」列：密码不要放在共享表里，删掉这一列，用 doc config secret set <名称> 存进钥匙串")
            return r, names
    raise DocError(f"{name} 前 10 行没有找到「{key}」这一列")


def every(cfg: Config) -> dict[str, dict]:
    """编号（没有编号的用名称）→ 合并后的单位，含它的全部角色。"""
    out: dict[str, dict] = {}
    for role in ("公司", "客户", "供应商"):
        for r in read(cfg, role):
            r.pop("行")
            key = r.get("编号") or next((k for k, x in out.items() if x["名称"] == r["名称"]), r["名称"])
            got = out.setdefault(key, {"角色": []})
            got["角色"].append(role)
            for k, v in r.items():
                got[k] = got.get(k) or v
    return out


def find(cfg: Config, text: str, role: str = "") -> dict | None:
    """按编号、全称、简称，或只对应一个单位的关键词。"""
    if not text or not cfg.root or not cfg.base.is_dir():
        return None
    rows = [r for r in every(cfg).values() if not role or role in r["角色"]]
    got = [r for r in rows if text in (r.get("编号"), r["名称"], r.get("简称"))] or [r for r in rows if text in r["名称"]]
    if len(got) > 1:
        raise DocError(f"「{text}」对应多个单位：{'、'.join(r['名称'] for r in got[:6])}，写全称或编号")
    return got[0] if got else None


def contacts(cfg: Config, unit: dict) -> list[dict]:
    return [r for r in read(cfg, "联系人") if (unit.get("编号") and r.get("单位编号") == unit["编号"]) or r.get("单位") == unit["名称"]]


def snapshot(cfg: Config, unit: dict | None) -> dict:
    """放进档案的那份：只取文件会用到的字段。"""
    if not unit:
        return {}
    got = {k: unit.get(k, "") for k in UNIT if k != "备注" and unit.get(k)} | {"角色": unit["角色"], "快照日期": config.today().isoformat()}
    if people := contacts(cfg, unit):
        got["联系人"] = " ".join(x for x in (people[0]["姓名"], people[0].get("电话", "")) if x)
    return got


def new_id(cfg: Config) -> str:
    used = {r.get("编号") for role in FILES for r in read(cfg, role)}
    while True:
        got = "D" + "".join(secrets.choice(ALPHABET) for _ in range(6))
        if got not in used:
            return got


def init(cfg: Config) -> Plan:
    """建好四本空表和品牌素材目录；已有的不动。"""
    from .engine.make_xlsx import Sheet, to_bytes

    plan = Plan("新建共享基础资料", cfg.base)
    plan.folder(cfg.base / BRAND)
    for role, name in FILES.items():
        if (cfg.base / name).exists():
            continue
        cols = list(fields(role))
        s = Sheet(name[:-5], [12 if c == "编号" else 30 if c in ("名称", "地址", "单位") else 20 for c in cols])
        s.head(cols)
        s.wb.properties.creator = ""
        plan.write(cfg.base / name, to_bytes(s.wb))
    return plan


def add(cfg: Config, role: str, values: dict[str, str]) -> tuple[Plan, str]:
    """新增一行；别的表里已有同名单位时沿用它的编号和资料。"""
    key = "姓名" if role == "联系人" else "名称"
    if not values.get(key):
        raise DocError(f"要写 {key}=")
    if bad := [k for k in values if k not in fields(role) or k == "编号"]:
        raise DocError(f"{role}没有字段「{'、'.join(bad)}」" if bad != ["编号"] else "编号自动生成，不用写")
    f = path(cfg, role)
    if not f.is_file():
        raise DocError(f"还没有 {f.name}，先运行 doc config base init")
    raw, seen = f.read_bytes(), file_hash(f)
    lossless(raw, f.name)
    if role == "联系人":
        unit = find(cfg, values.get("单位编号") or values.get("单位", ""))
        if not unit:
            raise DocError("要写已有的单位：单位=<名称>，没有就先加单位")
        values |= {"单位编号": unit.get("编号", ""), "单位": unit["名称"]}
        number = new_id(cfg)
    else:
        if any(r["名称"] == values["名称"] for r in read(cfg, role)):
            raise DocError(f"{f.name} 里已经有「{values['名称']}」")
        same = next((r for r in every(cfg).values() if r["名称"] == values["名称"]), None)
        number = (same or {}).get("编号") or new_id(cfg)
        values = {k: (same or {}).get(k, "") for k in UNIT if k not in ("编号", "备注") and (same or {}).get(k)} | values
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    ws = wb.active
    at, names = _head(ws, f.name, role)
    if missing := [k for k in ("编号", *values) if k not in names.values()]:
        raise DocError(f"{f.name} 缺少列：{'、'.join(missing)}")
    last = max([at, *(r["行"] for r in read(cfg, role))])
    for c, n in names.items():
        if (v := number if n == "编号" else values.get(n, "")):
            cell = ws.cell(last + 1, c, v)
            cell.number_format = "@"  # 账号和信用代码不能变成数字
    out = io.BytesIO()
    wb.save(out)
    plan = Plan(f"新增{role} {values[key]}", cfg.base)
    plan.write(f, out.getvalue(), f"第 {last + 1} 行，编号 {number}", seen=seen)
    return plan, number


def number(cfg: Config) -> Plan:
    """给手工加的、还没有编号的行补上编号；同名单位共用一个。"""
    plan, known = Plan("补基础资料编号", cfg.base), {r["名称"]: r["编号"] for r in every(cfg).values() if r.get("编号")}
    for role in FILES:
        rows = [r for r in read(cfg, role) if not r.get("编号")]
        if not rows:
            continue
        f = path(cfg, role)
        raw, seen = f.read_bytes(), file_hash(f)
        lossless(raw, f.name)
        wb = openpyxl.load_workbook(io.BytesIO(raw))
        at, names = _head(wb.active, f.name, role)
        col = next((c for c, n in names.items() if n == "编号"), None)
        if col is None:
            raise DocError(f"{f.name} 没有「编号」列，先加上这一列")
        for r in rows:
            got = known.setdefault(r["名称"], new_id(cfg)) if role != "联系人" else new_id(cfg)
            wb.active.cell(r["行"], col, got)
        out = io.BytesIO()
        wb.save(out)
        plan.write(f, out.getvalue(), f"{len(rows)} 行补编号", seen=seen)
    return plan


def problems(cfg: Config) -> list[str]:
    out = []
    for role in FILES:
        rows = read(cfg, role)
        ids = [r["编号"] for r in rows if r.get("编号")]
        out += [f"{FILES[role]} 第 {r['行']} 行没有编号" for r in rows if not r.get("编号")]
        out += [f"{FILES[role]} 的编号 {x} 重复" for x in sorted({x for x in ids if ids.count(x) > 1})]
    for key, name in (("统一社会信用代码", "信用代码"), ("名称", "名称")):
        seen: dict[str, tuple[str, str]] = {}
        for role in ("公司", "客户", "供应商"):
            for r in read(cfg, role):
                old = seen.setdefault(r.get("编号") or r["名称"], (r.get(key, ""), FILES[role]))
                if old[0] and r.get(key) and old[0] != r[key]:
                    out.append(f"{r.get('编号')} 在 {old[1]} 和 {FILES[role]} 里的{name}不一样")
    return out


def brand(cfg: Config) -> list[tuple[str, bool]]:
    """(文件名, 是不是印章或签名)。印章和签名只登记，从不放进文件。"""
    folder = cfg.base / BRAND
    if not folder.is_dir():
        return []
    return [(p.name, bool(re.search(r"章|签名|签字|seal|sign", p.stem, re.I))) for p in sorted(folder.iterdir()) if p.is_file() and not p.name.startswith(".")]
