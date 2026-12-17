"""项目的字段、状态、资料、待办和检查：只读文件名、日期和 项目概览.md，不写任何东西。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import ProjectError, naming, overview
from .config import PHASES, Config
from .overview import Overview, day

STATUSES = ("跟进中", "待实施", "实施中", "待验收", "已竣工", "未成交", "已暂停", "已终止")
ARCHIVED = ("已竣工", "未成交", "已终止")
ACTIVE = ("跟进中", "待实施", "实施中", "待验收")
MODES = ("简单", "标准")
DEVICE_MODES = ("不管理", "简单", "详细")
PROGRESS_MODES = ("无", "简单", "完整")
SETTINGS = ("已具备", "待补充", "不适用", "未到阶段")
UNSET = "未选择"

TEXT = ("项目名称", "城市", "所属公司", "项目类别", "客户", "联系人", "电话", "地址", "项目经理", "项目编号")
DATES = ("创建日期", "计划开始", "计划结束", "实际竣工", "签约日期", "最近跟进")
MONEY = ("报价金额", "合同金额")
CHOICES = {"管理模式": (*MODES, UNSET), "状态": STATUSES, "设备管理": DEVICE_MODES, "进度模式": PROGRESS_MODES}
FIELDS = ("项目名称", "城市", "所属公司", "项目类别", "子系统", "管理模式", "状态", "客户", "联系人", "电话", "地址",
          "项目经理", "项目编号", "创建日期", "计划开始", "计划结束", "实际竣工", "报价金额", "合同金额", "签约日期",
          "最近跟进", "设备管理", "进度模式", "Obsidian")
PHASE_OF = {"跟进中": "前期", "待实施": "实施准备", "实施中": "实施", "待验收": "验收", "已竣工": "竣工"}
IMAGES = frozenset({".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".mp4", ".mov"})
TASK_FIELDS = ("名称", "负责人", "计划开始", "计划结束", "实际开始", "实际结束", "依赖", "备注")


def money(value: object, what: str = "金额") -> int | float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ProjectError(f"{what}「{value}」不是数字")
    try:
        n = float(str(value).replace(",", "").replace("，", "").removeprefix("¥").removesuffix("元").strip())
    except ValueError:
        raise ProjectError(f"{what}「{value}」不是数字") from None
    if not 0 <= n < 1e13:
        raise ProjectError(f"{what}「{value}」超出范围")
    return int(n) if n.is_integer() else n


def value_of(key: str, raw: object, cfg: Config) -> object:
    """把命令行或 Excel 里的值变成该字段的值；自定义字段原样保存。"""
    if isinstance(raw, str):
        raw = raw.strip()
    if raw in ("", None):
        if key in ("项目名称", "城市", "所属公司", "状态"):
            raise ProjectError(f"{key}不能为空")
        return None
    if key in DATES:
        return day(raw, key)
    if key in MONEY:
        return money(raw, key)
    if key in CHOICES:
        if raw not in CHOICES[key]:
            raise ProjectError(f"{key}「{raw}」不对；可选：{'、'.join(CHOICES[key])}")
        return raw
    if key == "项目类别":
        if raw not in cfg.categories:
            raise ProjectError(f"项目类别「{raw}」不对；可选：{'、'.join(cfg.categories)}")
        return raw
    if key == "子系统":
        return [s for s in re.split(r"[,，、\s]+", raw) if s] if isinstance(raw, str) else list(raw)
    if key in TEXT:
        return str(raw)
    return raw


@dataclass
class Material:
    name: str
    phase: str
    need: str
    state: str
    files: list[str] = field(default_factory=list)
    manual: bool = False

    @property
    def lacking(self) -> bool:
        return self.state == "待补充" and (self.need == "必备" or self.manual)


@dataclass
class Issue:
    kind: str  # 读取错误 缺失 逾期 临近 偏差 待登记 待确认 失效链接 长期未跟进
    text: str


@dataclass
class Project:
    folder: Path
    company: str
    ov: Overview
    cfg: Config
    files: list[str]
    seen: str | None = None  # 读取时 项目概览.md 的哈希，写回时核对

    @property
    def meta(self):
        return self.ov.meta

    def get(self, key: str, default=None):
        v = self.meta.get(key)
        return default if v is None else v

    def items(self, key: str) -> list[dict]:
        v = self.meta.get(key)
        if v is None:
            return []
        if not isinstance(v, list) or not all(isinstance(i, dict) for i in v):
            raise ProjectError(f"{self.folder.name}/{overview.NAME} 的「{key}」要是一组「- 名称: …」")
        return v

    def words(self, key: str) -> list[str]:
        v = self.meta.get(key)
        if v is None:
            return []
        return [str(i) for i in v] if isinstance(v, list) else [str(v)]

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def simple(self) -> bool:
        """只记录资料：不核对类别、状态和它们引出的事项；从标准切过来时数据都留着。"""
        return self.get("管理模式") == "简单"

    @property
    def status(self) -> str:
        return str(self.get("状态", "" if self.simple else "跟进中"))

    @property
    def phase(self) -> str:
        return PHASE_OF.get(self.status) or PHASE_OF.get(str(self.get("暂停前状态")), "前期")

    @property
    def wanted(self) -> Path | None:
        """按概览里的公司、城市和名称，文件夹应该在哪。"""
        company = naming.part(self.get("所属公司", self.company), "所属公司")
        name = naming.folder(self.get("城市"), self.get("项目名称"))
        return self.folder.parents[2] / company / self.cfg["客户项目目录"] / name

    # ── 资料 ──
    def materials(self) -> list[Material]:
        rows = self.items("资料")
        own = assign(rows, self.files, self.cfg)
        out, now = [], PHASES.index(self.phase)
        for r in rows:
            name, phase, need = str(r.get("名称")), r.get("阶段", "前期"), r.get("要求", "可选")
            if phase not in PHASES:
                raise ProjectError(f"{self.name} 的资料「{name}」阶段「{phase}」不对；可选：{'、'.join(PHASES)}")
            found, manual = own.get(name, []), r.get("设置")
            if manual and manual not in SETTINGS:
                raise ProjectError(f"{self.name} 的资料「{name}」设置「{manual}」不对；可选：{'、'.join(SETTINGS)}")
            state = manual or ("已具备" if found else "未到阶段" if PHASES.index(phase) > now else "待补充")
            out.append(Material(name, phase, need, state, found, bool(manual)))
        return out

    # ── 待确认 ──
    def pending(self) -> list[str]:
        out = []
        try:
            if self.wanted != self.folder:
                out.append(f"文件夹应为 {self.wanted.parent.parent.name}/{self.wanted.name}，现在是 {self.company}/{self.name}")
        except ProjectError as e:
            out.append(str(e))
        seen = self.meta.get("已确认状态")
        if not self.simple and seen is not None and seen != self.status:
            out.append(f"状态从「{seen}」改成了「{self.status}」，后续事项还没处理")
        for k in self.words("待确认"):
            if self.simple and k in ("状态", "项目类别"):
                continue
            if (v := self.get(k)) is not None:
                out.append(f"{k}是推测的：{v}")
            elif k != "城市":  # 城市没填，上面已经说了
                out.append(f"{k}还没有填")
        return out

    def issues(self, today: date | None = None) -> list[Issue]:
        today = today or date.today()
        out = [Issue("待确认", t) for t in self.pending()] + [Issue("待登记", t) for t in self.words("待办") if not self.simple]
        for key, choices in CHOICES.items():
            if (v := self.meta.get(key)) is not None and v not in choices:
                out.append(Issue("读取错误", f"{key}「{v}」不对；可选：{'、'.join(choices)}"))
        for key in DATES:
            day(self.meta.get(key), key)
        for key in MONEY:
            money(self.meta.get(key), key)
        out += [Issue("失效链接", t) for t in self.broken_links()]
        if self.get("管理模式") == "标准" and self.status not in ("未成交", "已终止"):
            out += [Issue("缺失", f"{m.phase}：{m.name}") for m in self.materials() if m.lacking]
        if self.status in ARCHIVED or self.status == "已暂停":
            return out
        near, slack = self.cfg["临近天数"], self.cfg["偏差天数"]

        def due(name: str, plan: date | None) -> None:
            if plan and plan < today:
                out.append(Issue("逾期", f"{name} 计划 {plan}，已过 {(today - plan).days} 天"))
            elif plan and plan <= today + timedelta(days=near):
                out.append(Issue("临近", f"{name} 计划 {plan}，还有 {(plan - today).days} 天"))

        rows, end = self.schedule(), "计划结束"
        for r in rows:
            if r["完成"] is None:
                due(r["名称"], r["计划"])
            if r["偏差"] is not None and r["完成"] and abs(r["偏差"]) > slack:
                out.append(Issue("偏差", f"{r['名称']} {'晚' if r['偏差'] > 0 else '早'}了 {abs(r['偏差'])} 天"))
        if self.get("实际竣工") is None:
            due("项目" + end, day(self.get(end), end))
        last = day(self.get("最近跟进"), "最近跟进") or day(self.get("创建日期"), "创建日期")
        if last and not self.simple and (today - last).days > self.cfg["未跟进天数"]:
            out.append(Issue("长期未跟进", f"上次跟进 {last}，已有 {(today - last).days} 天"))
        return out

    def schedule(self) -> list[dict]:
        """当前进度模式的每一项：名称、计划（完成日）、完成、偏差天数。"""
        mode = self.get("进度模式", "无")
        out = []
        for r in self.items("节点") if mode == "简单" else self.items("任务") if mode == "完整" else []:
            name = str(r.get("名称"))
            plan = day(r.get("计划" if mode == "简单" else "计划结束"), f"{name} 的计划")
            done = day(r.get("实际" if mode == "简单" else "实际结束"), f"{name} 的实际")
            out.append({"名称": name, "计划": plan, "完成": done, "偏差": (done - plan).days if done and plan else None})
        return out

    def broken_links(self) -> list[str]:
        """正文里指向本地文件、但文件不在的链接。程序写的小节每次重写，不算。"""
        out = []
        for target in re.findall(r"\]\((<[^>\n]+>|[^)\s]+)\)", overview.BLOCK.sub("", self.ov.body)):
            target = urllib.parse.unquote(target.strip("<>")).split("#")[0]
            if target and not re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target) and not (self.folder / target).exists():
                out.append(target)
        return out


def keywords(item: dict) -> list[str]:
    words = item.get("关键词") or [item.get("名称")]
    return [naming.nfc(str(w)) for w in (words if isinstance(words, list) else [words])]


def assign(rows: list[dict], files: list[str], cfg: Config) -> dict[str, list[str]]:
    """每个文件归给文件名里命中最长关键词的那项资料；分类目录里认不出的图片归给唯一使用该分类的资料。"""
    owner: dict[str, list[str]] = {}
    for r in rows:
        if r.get("分类"):
            owner.setdefault(cfg["分类目录"].get(r["分类"], r["分类"]), []).append(str(r["名称"]))
    out: dict[str, list[str]] = {}
    fixed = {naming.nfc(str(f)): str(r["名称"]) for r in rows for f in r.get("文件") or []}
    for f in files:
        if naming.nfc(f) in fixed:
            out.setdefault(fixed[naming.nfc(f)], []).append(f)
            continue
        base = naming.nfc(f.rpartition("/")[2])
        if "草稿" in base:  # 草稿不算已具备
            continue
        best = max(((len(w), str(r["名称"])) for r in rows for w in keywords(r) if w in base), key=lambda x: x[0], default=None)
        if best:
            out.setdefault(best[1], []).append(f)
        elif "/" in f and len(names := owner.get(naming.nfc(f.split("/")[0]), [])) == 1 and Path(f).suffix.lower() in IMAGES:
            out.setdefault(names[0], []).append(f)
    return out


def files_in(folder: Path, cfg: Config) -> tuple[list[str], str]:
    """项目里的文件（相对路径）和整个目录的指纹。历史版本、隐藏文件、概览和带密码字样的文件不列。"""
    found, mark = [], hashlib.sha256()
    for at, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and naming.nfc(d) != cfg["历史目录"]
                         and not os.path.islink(os.path.join(at, d)))
        for n in sorted(names):
            if n.startswith((".", "~$")) or n == "Icon\r":
                continue
            path = os.path.join(at, n)
            try:
                st = os.stat(path)
            except OSError:
                continue
            rel = os.path.relpath(path, folder)
            mark.update(f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\n".encode())
            if naming.nfc(n) not in (overview.NAME, "归档清单.md") and not any(w in naming.nfc(n) for w in cfg["不列出"]):
                found.append(rel)
    return found, mark.hexdigest()[:20]


def load(folder: Path, cfg: Config) -> Project:
    ov, seen = overview.load(folder)
    return Project(folder, folder.parent.parent.name, ov, cfg, files_in(folder, cfg)[0], seen)


def companies(cfg: Config) -> list[Path]:
    return sorted(p for p in cfg.need_root().iterdir()
                  if p.is_dir() and not p.name.startswith(".") and (p / cfg["客户项目目录"]).is_dir())


def folders(cfg: Config) -> list[Path]:
    """客户项目目录下的每个文件夹（受管和未接管的都算）。"""
    return [p for c in companies(cfg) for p in sorted((c / cfg["客户项目目录"]).iterdir())
            if p.is_dir() and not p.is_symlink() and not p.name.startswith(".") and p.name != cfg["历史目录"]]


def stamp(item: dict) -> str:
    """模板项的指纹，写进项目；对不上就是在项目里改过。"""
    body = {k: item.get(k) for k in ("阶段", "要求", "关键词", "分类", "子系统") if item.get(k)}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8]


def from_template(item: dict) -> dict:
    return {**item, "基准": stamp(item)}


@dataclass
class Change:
    kind: str  # 新增 | 更新 | 移除 | 保留
    name: str
    text: str
    item: dict | None = None


def upgrade(p: Project) -> list[Change]:
    """现在的模板和项目里资料清单的差异。在项目里改过、手工设过状态或自己加的都保留。"""
    category = p.get("项目类别")
    if not category:
        raise ProjectError(f"{p.name} 还没有项目类别")
    new = {i["名称"]: i for i in p.cfg.template(category, p.words("子系统"))}
    have, out = {str(r.get("名称")): r for r in p.items("资料")}, []
    removed = p.words("已移除资料")
    for name, item in new.items():
        row = have.get(name)
        if row is None:
            if name not in removed:
                out.append(Change("新增", name, f"{item['阶段']}，{item['要求']}", item))
        elif stamp(item) != row.get("基准"):
            if row.get("基准") and stamp(row) == row["基准"]:
                diff = [f"{k} {_show(row.get(k))} → {_show(item.get(k))}" for k in ("阶段", "要求", "关键词", "分类", "子系统")
                        if row.get(k) != item.get(k)]
                out.append(Change("更新", name, "；".join(diff), item))
            elif stamp(item) != stamp(row):
                out.append(Change("保留", name, "项目里改过，不动", None))
    for name, row in have.items():
        if name not in new and row.get("基准"):
            if stamp(row) == row["基准"] and not row.get("设置"):
                out.append(Change("移除", name, "新模板里没有了"))
            else:
                out.append(Change("保留", name, "新模板里没有了，但项目里改过或设过状态"))
    return out


def _show(v) -> str:
    return "、".join(map(str, v)) if isinstance(v, list) else str(v or "无")
