"""标签：物品或库存行的二维码，排成可打印的 HTML，或单张 PNG。"""
from __future__ import annotations

import html
import io
from pathlib import Path

import segno

from . import master
from .base import StockError, q
from .db import Db
from .master import title


def find(db: Db, names: list[str]) -> list[dict]:
    out = []
    for n in names:
        s = db.one("SELECT s.*, b.code batch, i.name, i.brand, i.model, i.spec, i.unit FROM stock s JOIN batch b ON b.id=s.batch_id JOIN item i ON i.id=s.item_id WHERE s.code=?", n.removeprefix("stock:seg:").upper())
        if s:
            out.append({"内容": f"stock:seg:{s['code']}", "名称": title(s), "编号": s["code"], "说明": s["serial"] or (f"{q(s['qty'])} {s['unit']}" if s["segment"] else s["batch"])})
        else:
            it = master.item(db, n, active=False)
            out.append({"内容": f"stock:item:{it['code']}", "名称": title(it), "编号": it["code"], "说明": it["unit"]})
    return out


def write(labels: list[dict], path: Path) -> Path:
    path = path.expanduser()
    if path.exists():
        raise StockError(f"{path} 已存在，不覆盖")
    if not labels:
        raise StockError("没有要打印的标签")
    if path.suffix.lower() == ".png":
        if len(labels) != 1:
            raise StockError("PNG 一次只能一张；多张用 .html")
        data = io.BytesIO()
        segno.make(labels[0]["内容"], error="m").save(data, kind="png", scale=10, border=4)
        raw = data.getvalue()
    elif path.suffix.lower() == ".html":
        cards = "".join(f"<div>{segno.make(x['内容'], error='m').svg_inline(scale=3, border=2)}<p><b>{html.escape(x['名称'])}</b><br>{html.escape(x['编号'])}<br>{html.escape(str(x['说明']))}</p></div>" for x in labels)
        raw = ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>标签</title><style>@page{margin:8mm}body{font:9pt sans-serif;display:flex;flex-wrap:wrap;gap:3mm;margin:0}"
               "div{display:flex;align-items:center;width:62mm;height:28mm;border:1px dashed #999;box-sizing:border-box;overflow:hidden;break-inside:avoid}svg{width:26mm;height:26mm;flex:none}"
               f"p{{margin:0;overflow-wrap:anywhere}}</style><body>{cards}</body></html>").encode()
    else:
        raise StockError("标签文件要以 .html 或 .png 结尾")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb") as f:
        f.write(raw)
    return path
