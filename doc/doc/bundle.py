"""资料组合：按项目类型、系统和阶段列出要准备的文件，只补缺的草稿，签署件和定稿不碰。"""
from __future__ import annotations

import re
from pathlib import Path

from . import DocError, archive, config, db, library, money
from .archive import Project
from .config import Config
from .engine import fill_docx
from .journal import Plan, file_hash

STAGE = {"前期": "调研、方案和报价", "合同": "合同和清单", "施工": "开工、施工和变更", "验收": "验收、培训和移交"}
TYPE = {"智慧消防": "火灾报警、物联网消防和远程监控", "弱电智能化": "网络、安防、广播等"}
SYSTEM = {"火灾报警": "消防主机接入和报警", "消防水": "水压、水位和泵房监测", "电气火灾": "电气火灾监测", "视频监控": "摄像机、存储和平台", "门禁管理": "门禁点位和权限", "综合布线": "线缆、配线和链路",
          "网络工程": "交换、无线和 IP 规划", "公共广播": "背景音乐和应急广播", "停车场管理": "车道、识别和收费"}
NEED = {"必备": "缺少时列出", "按需": "用到时再做"}
ACTION = {"show": "查看组合里有哪些文件", "check": "列出项目缺哪些文件", "make": "补齐缺的草稿，更新没改过的草稿", "save": "把调整后的组合存成自己的"}
# 文件 → (模板或做法, 认文件名的词)
ITEM = {
    "现场勘察记录": ("", r"勘察|勘测|调研"), "施工方案": ("施工实施方案", r"施工(实施)?方案|施工组织"), "技术方案": ("", r"技术方案|方案书"), "报价单": ("报价", r"报价"),
    "合同": ("合同", r"合同"), "保密协议": ("合同", r"保密协议"), "设备清单": ("设备清单", r"设备清单"), "开工报告": ("开工报告", r"开工报告"), "隐蔽工程验收记录": ("隐蔽工程验收记录", r"隐蔽"),
    "变更签证": ("变更签证", r"变更|签证"), "到货验收记录": ("", r"到货"), "设备安装验收单": ("清单转验收单", r"安装验收"), "软件验收单": ("清单转验收单", r"软件验收"),
    "培训验收单": ("培训验收单", r"培训"), "竣工验收单": ("竣工验收单", r"竣工验收"), "移交清单": ("移交清单", r"移交"),
}
BASE = {
    "前期": [("现场勘察记录", "必备"), ("技术方案", "必备"), ("报价单", "必备"), ("保密协议", "按需")],
    "合同": [("合同", "必备"), ("设备清单", "必备")],
    "施工": [("施工方案", "必备"), ("开工报告", "必备"), ("到货验收记录", "必备"), ("隐蔽工程验收记录", "按需"), ("变更签证", "按需")],
    "验收": [("设备安装验收单", "必备"), ("培训验收单", "必备"), ("竣工验收单", "必备"), ("移交清单", "必备")],
}
MORE = {"智慧消防": {"验收": [("软件验收单", "必备")]}, "弱电智能化": {"验收": [("软件验收单", "按需")]},
        "综合布线": {"施工": [("隐蔽工程验收记录", "必备")]}, "火灾报警": {"施工": [("隐蔽工程验收记录", "必备")]}, "视频监控": {"验收": [("软件验收单", "必备")]}, "门禁管理": {"验收": [("软件验收单", "必备")]}}


def items(kind: str = "", systems: list[str] = (), stages: list[str] = (), name: str = "") -> list[dict]:
    """组合的内容：自己存的，或按类型、系统、阶段拼出来的。"""
    if name:
        row = db.one("SELECT * FROM bundle WHERE name=?", name)
        if not row:
            raise DocError(f"没有组合「{name}」，有：{'、'.join(r['name'] for r in saved()) or '（还没有）'}")
        return [x for x in db.load(row["data"])["文件"] if not stages or x["阶段"] in stages]
    for v, table, what in ([(kind, TYPE, "类型")] if kind else []) + [(s, SYSTEM, "系统") for s in systems] + [(s, STAGE, "阶段") for s in stages]:
        if v not in table:
            raise DocError(f"没有{what}「{v}」，可选：{'、'.join(table)}")
    out: dict[tuple, str] = {}
    for source in (BASE, MORE.get(kind, {}), *(MORE.get(s, {}) for s in systems)):
        for stage, rows in source.items():
            for doc, need in rows:
                if need == "必备" or (stage, doc) not in out:
                    out[stage, doc] = need
    return [{"阶段": s, "文件": d, "要求": n} for s in STAGE if not stages or s in stages for (x, d), n in out.items() if x == s]


def adjust(rows: list[dict], add: list[str], remove: list[str]) -> list[dict]:
    """--add 阶段:文件[:要求]，--remove 文件。"""
    rows = [dict(r) for r in rows]
    for text in remove:
        if not any(r["文件"] == text for r in rows):
            raise DocError(f"组合里没有「{text}」")
        rows = [r for r in rows if r["文件"] != text]
    for text in add:
        stage, _, rest = text.partition(":")
        doc, _, need = rest.partition(":")
        if stage not in STAGE or not doc or (need or "必备") not in NEED:
            raise DocError(f"「{text}」写成 阶段:文件:要求，阶段可选 {'、'.join(STAGE)}，要求可选 {'、'.join(NEED)}")
        rows = [r for r in rows if (r["阶段"], r["文件"]) != (stage, doc)] + [{"阶段": stage, "文件": doc, "要求": need or "必备"}]
    return sorted(rows, key=lambda r: list(STAGE).index(r["阶段"]))


def saved() -> list[dict]:
    return db.rows("SELECT * FROM bundle ORDER BY name")


def save(name: str, rows: list[dict]) -> Plan:
    plan = Plan(f"保存组合 {name}")
    old = db.one("SELECT id FROM bundle WHERE name=?", name)
    plan.row("bundle", old["id"] if old else db.new_id(), {"name": name, "data": db.dump({"文件": rows})}, f"组合 {name}：{len(rows)} 项")
    return plan


def status(p: Project, rows: list[dict]) -> list[dict]:
    """每项在不在：已签（人工登记过签署件）、已有、草稿 或 缺少。文件名写着已签、盖章的不算已签。"""
    files = archive.candidates(p.folder)
    signed = {r["path"] for r in db.rows("SELECT path FROM file WHERE role='签署件'")}
    kept = {r["path"] for r in db.rows("SELECT path FROM file WHERE role='原件'")}
    out = []
    for r in rows:
        rx = ITEM.get(r["文件"], ("", re.escape(r["文件"])))[1]
        hit = [f for f in files if re.search(rx, f.stem) and archive.INSIDE not in f.relative_to(p.folder).parts]
        if r["文件"] == "设备清单":
            hit = [f for f in hit if "验收" not in f.stem]
        sure = [f for f in hit if str(f) in signed]
        done = [f for f in hit if "_草稿" not in f.stem or str(f) in kept]
        state = "已签" if sure else "已有" if done else "草稿" if hit else "缺少"
        out.append(r | {"状态": state, "位置": [str(f.relative_to(p.folder)) for f in (sure or done or hit)]})
    return out


def known(cfg: Config, p: Project) -> dict[str, str]:
    """项目资料里能带进模板的：只用档案和设置里已有的，没有的留空。"""
    rows = archive.search(project=p.name, company=p.company)
    deal = next((a for a in rows if a["kind"] == "合同" and a["state"] not in ("已作废", "已终止")), None) or next((a for a in rows if a["kind"] == "报价" and a["state"] not in ("已作废", "未成交")), None)
    d = config.today()
    today = f"{d.year}年{d.month}月{d.day}日"
    out = {**dict.fromkeys(("项目名称", "工程名称", "项目"), p.subject), **dict.fromkeys(("施工单位", "编制单位", "培训单位", "报价单位", "移交单位"), p.company), **dict.fromkeys(("编制日期", "报价日期"), today)}
    if deal:
        out |= dict.fromkeys(("建设单位", "客户", "接收单位", "使用单位"), deal["party_name"])
        if deal["kind"] == "合同":
            out["合同编号"] = deal["no"]
            if deal["amount"]:
                out |= {"合同总价（小写）": money.show(money.num(deal["amount"]))}
    return {k: v for k, v in out.items() if v}


def draft(cfg: Config, p: Project, doc: str) -> tuple[bytes, str, str] | None:
    """(内容, 扩展名, 模板来源)；要单独制作的返回 None。"""
    name = ITEM.get(doc, (doc, ""))[0]
    if name in ("", "报价", "合同", "清单转验收单"):
        return None
    t = library.get(name)
    rows = archive.search(project=p.name, company=p.company)
    customer = next((a["party_name"] for a in rows if a["party_name"]), "")
    src, source = library.choose(t, customer, p.name, p.company)
    if src.suffix == ".xlsx":
        return src.read_bytes(), ".xlsx", source
    import tempfile

    f = fill_docx.Template(src)
    f.fill({k: v for k, v in known(cfg, p).items() if k in f.keys()})
    with tempfile.TemporaryDirectory(prefix="doc-bundle-") as tmp:
        f.save(Path(tmp) / "a.docx")
        return (Path(tmp) / "a.docx").read_bytes(), ".docx", source


KIND = {"施工方案": "方案", "设备清单": "清单", "移交清单": "清单"}


def make(cfg: Config, p: Project, rows: list[dict], optional: bool = False) -> Plan:
    """补缺的草稿；自己生成、之后没人改过、内容有变化的草稿才更新。"""
    plan = Plan(f"补齐资料 {p.name}", p.name)
    for r in status(p, rows):
        if r["状态"] in ("已签", "已有"):
            plan.notes.append(f"{r['文件']}：{r['状态']}，跳过")
            continue
        if r["要求"] == "按需" and not optional and r["状态"] == "缺少":
            continue
        got = draft(cfg, p, r["文件"])
        if got is None:
            plan.notes.append(f"{r['文件']}：要单独制作，{how(r['文件'], p)}")
            continue
        raw, suffix, source = got
        path = p.folder / f"{archive.safe(p.subject)}_{r['文件']}_草稿{suffix}"
        old = db.one("SELECT f.*, a.id aid FROM file f JOIN archive a ON a.id=f.archive WHERE f.path=? AND f.role='草稿'", str(path))
        if path.exists():
            if not old or db.one("SELECT id FROM file WHERE path=? AND role<>'草稿'", str(path)) or file_hash(path) != old["sha256"]:
                plan.notes.append(f"{path.name} 已经有人填过，没有动")
                continue
            if _same(path, raw):
                continue
            n = archive.add_version(plan, old["aid"], {}, "资料有变化")
            plan.write(path, raw, "更新草稿", seen=old["sha256"])
            archive.add_file(plan, old["aid"], n, "草稿", path, raw)
            continue
        if r["状态"] == "草稿":
            plan.notes.append(f"{r['文件']} 已有草稿：{'、'.join(r['位置'])}，没有动")
            continue
        plan.write(path, raw, f"模板：{source}", seen=None)
        key = archive.register(plan, KIND.get(r["文件"], "验收"), f"{p.subject}{r['文件']}", company=p.company, project=p)
        archive.add_version(plan, key, {}, "生成草稿")
        archive.add_file(plan, key, 1, "草稿", path, raw)
    return plan


def _same(path: Path, raw: bytes) -> bool:
    """压缩包里的时间不算变化，比内容。"""
    import io
    import zipfile

    with zipfile.ZipFile(path) as a, zipfile.ZipFile(io.BytesIO(raw)) as b:
        return {n: a.read(n) for n in a.namelist()} == {n: b.read(n) for n in b.namelist()}


def how(doc: str, p: Project) -> str:
    name = ITEM.get(doc, ("", ""))[0]
    return {"报价": f"doc quote new <标题> --project {p.name} --from <清单>", "合同": f"doc contract new {'保密协议' if doc == '保密协议' else '<类型>'} --project {p.name}",
            "清单转验收单": f"doc form <清单> --acceptance {'软件' if '软件' in doc else '设备'}"}.get(name, f"先存一份私有模板：doc template add <文件> --as {doc} --scope 公司 --owner {p.company}")


