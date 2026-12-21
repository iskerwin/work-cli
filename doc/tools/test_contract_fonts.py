# /// script
# requires-python = ">=3.11"
# dependencies = ["pymupdf"]
# ///
"""换字体测试：只改主题字体，用 Word 渲染，比对版面。用法：uv run test_contract_fonts.py 输出目录"""
import hashlib, json, os, re, subprocess, sys, unicodedata, zipfile
from pathlib import Path
import pymupdf
HERE = Path(__file__).resolve().parents[1] / "doc" / "engine"
import sys
sys.path.insert(0, str(HERE))
import build_contract_template as bt

T = Path(sys.argv[1]).resolve()
T.mkdir(parents=True, exist_ok=True)
FONTS = {
    "基准-黑体宋体": bt.BASE_FONTS,
    "微软雅黑-Arial": dict(major_ea="微软雅黑", minor_ea="微软雅黑", major_latin="Arial", minor_latin="Arial"),
    "楷体仿宋": dict(major_ea="楷体", minor_ea="仿宋", major_latin="Times New Roman", minor_latin="Times New Roman"),
    "等线-Georgia": dict(major_ea="等线", minor_ea="等线", major_latin="Georgia", minor_latin="Georgia"),
}
FILLED = dict(
    name="软件开发与系统集成技术服务合同（二〇二六年度框架协议）", no="HT-2026-001",
    party_a="示例科技股份有限公司", party_b="样例信息技术服务有限公司",
    credit_a="91000000MA00000001", credit_b="91000000MA00000002",
    addr_a="示例省示例市示例区示例路 1 号", addr_b="样例省样例市样例区样例路 2 号",
    contact_a="张三 13800000001", contact_b="李四 13800000002",
    sign_date="2026年11月5日", sign_place="示例市", amount_cn="壹拾万元整", amount_num="100,000.00",
)


def render(docx):
    pdf = docx.with_suffix(".pdf")
    if os.environ.get("REUSE_PDF") and pdf.exists():
        return pdf
    subprocess.run(["zsh", str(HERE / "office_convert.sh"), str(docx), str(pdf)], check=True, capture_output=True)
    return pdf


def layout(pdf):
    d = pymupdf.open(pdf)
    pages, fonts = [], set()
    for pg in d:
        rows = {}
        for b in pg.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    if not s["text"].strip():
                        continue
                    fonts.add(s["font"].split("+")[-1])
                    y = round(s["origin"][1], 1)
                    rows.setdefault(y, []).append((s["origin"][0], s["text"]))
        out = []
        for y in sorted(rows):
            spans = sorted(rows[y])
            out.append(dict(y=y, x=round(spans[0][0], 1), text=unicodedata.normalize("NFKC", re.sub(r"\s", "", "".join(t for _, t in spans)))))
        lines = sorted({tuple(round(v, 0) for v in dr["rect"]) for dr in pg.get_drawings()})
        pages.append(dict(rows=out, rules=lines))
    return pages, sorted(fonts)


def merged_rows(pages):
    """按版面行合并：不同字体基线有细微差异时，把 y 相近的片段算作一行。"""
    res = []
    for p in pages:
        rows = []
        for r in p["rows"]:
            if rows and abs(r["y"] - rows[-1]["y"]) < 4:
                rows[-1]["text"] += r["text"]
            else:
                rows.append(dict(r))
        res.append(rows)
    return res


def compare(base, var):
    """比对每页的行数、每行字符数、基线、行首位置和线条位置。"""
    bm, vm = merged_rows(base), merged_rows(var)
    r = dict(pages=[len(bm), len(vm)], reflowed_rows=[], max_baseline_shift=0.0, x_shifts=[], rule_count_same=True, max_rule_shift=0.0)
    size = lambda x: len(x["text"].replace("_", ""))
    for i, (a, b) in enumerate(zip(bm, vm), 1):
        if len(a) != len(b):
            r["reflowed_rows"].append(dict(page=i, base=f"{len(a)} 行", var=f"{len(b)} 行"))
            continue
        for x, y in zip(a, b):
            if size(x) != size(y):
                r["reflowed_rows"].append(dict(page=i, base=x["text"], var=y["text"]))
            r["max_baseline_shift"] = max(r["max_baseline_shift"], abs(x["y"] - y["y"]))
            if abs(x["x"] - y["x"]) > 0.5:
                r["x_shifts"].append(dict(page=i, row=x["text"][:24], dx=round(y["x"] - x["x"], 1)))
    for a, b in zip(base, var):
        if len(a["rules"]) != len(b["rules"]):
            r["rule_count_same"] = False
            continue
        for ra in a["rules"]:
            d = min(max(abs(u - v) for u, v in zip(ra, rb)) for rb in b["rules"])
            r["max_rule_shift"] = max(r["max_rule_shift"], d)
    r["max_baseline_shift"] = round(r["max_baseline_shift"], 1)
    return r


def part_hashes(path):
    with zipfile.ZipFile(path) as z:
        return {n: hashlib.sha256(z.read(n)).hexdigest()[:12] for n in z.namelist()}


def static_checks(path):
    with zipfile.ZipFile(path) as z:
        doc = z.read("word/document.xml").decode()
        styles = z.read("word/styles.xml").decode()
        hf = z.read("word/header1.xml").decode() + z.read("word/footer1.xml").decode() + z.read("word/numbering.xml").decode()
    ppr_children = set(re.findall(r"<w:(\w+)[ />]", " ".join(re.findall(r"<w:pPr>(.*?)</w:pPr>", doc))))
    return dict(
        rFonts_in_document=doc.count("<w:rFonts"),
        rFonts_in_header_footer_numbering=hf.count("<w:rFonts"),
        literal_fonts_in_styles=len(re.findall(r'<w:rFonts[^>]*w:(ascii|hAnsi|eastAsia|cs)="', styles)),
        direct_font_size_in_document=doc.count("<w:sz "),
        direct_paragraph_props=sorted(ppr_children - {"pStyle", "sectPr", "pgSz", "pgMar"}),
    )


results = dict(static=None, fonts={}, filled={})
results["static"] = static_checks(bt.build(T / "static.docx", kind="docx"))
(T / "static.docx").unlink()

for group, values in [("fonts", None), ("filled", FILLED)]:
    base_pages = base_hash = None
    for label, f in FONTS.items():
        tag = "空白" if values is None else "填写"
        docx = bt.build(T / f"{tag}-{label}.docx", fonts=f, values=values, kind="docx")
        hashes = part_hashes(docx)
        pages, used = layout(render(docx))
        if base_pages is None:
            base_pages, base_hash = pages, hashes
            results[group][label] = dict(fonts_in_pdf=used, pages=len(pages))
        else:
            changed = sorted(k for k in hashes if hashes[k] != base_hash[k])
            results[group][label] = dict(fonts_in_pdf=used, changed_parts=changed, **compare(base_pages, pages))

(T / "结果.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
print(json.dumps(results, ensure_ascii=False, indent=1))
