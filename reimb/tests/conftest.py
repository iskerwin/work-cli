"""A made-up home: fake person, company and tax ID, everything under tmp_path, the real `reimb` run as a process."""

import io
import json
import os
import pty
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

PERSON, COMPANY, TAX = "报销人甲", "示例科技有限公司", "91440000MA00000000"


def number(n: int) -> str:
    return f"2644{n:016d}"


def xml(n, amount, day="2026-11-05", item="*餐饮服务*餐费", company=COMPANY, tax=TAX) -> bytes:
    return (f"<EInvoice><Header><EIid>{number(n)}</EIid></Header><EInvoiceData><BuyerInformation><BuyerIdNum>{tax}</BuyerIdNum><BuyerName>{company}</BuyerName>"
            f"</BuyerInformation><BasicInformation><TotalTax-includedAmount>{amount}</TotalTax-includedAmount></BasicInformation><IssuItemInformation>"
            f"<ItemName>{item}</ItemName></IssuItemInformation></EInvoiceData><TaxSupervisionInfo><InvoiceNumber>{number(n)}</InvoiceNumber>"
            f"<IssueTime>{day}</IssueTime></TaxSupervisionInfo></EInvoice>").encode()


def text(n, amount, day="2026-11-05", item="*餐饮服务*餐费", company=COMPANY, tax=TAX) -> str:
    y, m, d = day.split("-")
    return f"电子发票（普通发票） 发票号码：{number(n)} 开票日期：{y}年{m}月{d}日 {company} {tax} {item} ¥{amount}"


def pdf(*a, **k) -> bytes:
    """A real one-page PDF whose Chinese text is found through its ToUnicode map."""
    s = text(*a, **k)
    chars = sorted(set(s))
    code = {c: i + 1 for i, c in enumerate(chars)}
    cmap = "/CIDInit /ProcSet findresource begin 12 dict begin begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
    for i in range(0, len(chars), 90):
        part = chars[i:i + 90]
        cmap += f"{len(part)} beginbfchar\n" + "".join(f"<{code[c]:04X}> <{ord(c):04X}>\n" for c in part) + "endbfchar\n"
    cmap += "endcmap end end"
    draw = f"BT /F 10 Tf 20 700 Td <{''.join(f'{code[c]:04X}' for c in s)}> Tj ET"
    stream = lambda t: f"<< /Length {len(t)} >>\nstream\n{t}\nendstream"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R /Resources << /Font << /F 5 0 R >> >> >>", stream(draw),
            "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H /DescendantFonts [6 0 R] /ToUnicode 7 0 R >>",
            "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /X /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>", stream(cmap)]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    start = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{a:010d} 00000 n \n".encode() for a in at)
    return out + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()


def ofd(*a, **k) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Doc_0/Pages/Page_0/Content.xml", f"<ofd:Page xmlns:ofd='http://www.ofdspec.org/2016'><ofd:TextCode X='1'>{text(*a, **k)}</ofd:TextCode></ofd:Page>")
    return b.getvalue()


_DRAW = """ObjC.import("AppKit"); ObjC.import("CoreImage");
function run(a) {
  var image = $.NSImage.alloc.initWithSize($.NSMakeSize(1000, 700));
  image.lockFocus;
  $.NSColor.whiteColor.set; $.NSRectFill($.NSMakeRect(0, 0, 1000, 700));
  var f = $.CIFilter.filterWithName("CIQRCodeGenerator");
  f.setValueForKey($(a[1]).dataUsingEncoding($.NSUTF8StringEncoding), "inputMessage");
  var qr = $.NSCIImageRep.imageRepWithCIImage(f.outputImage);
  $.NSGraphicsContext.currentContext.imageInterpolation = $.NSImageInterpolationNone;
  qr.drawInRect($.NSMakeRect(30, 520, 160, 160));
  var font = $.NSDictionary.dictionaryWithObjectForKey($.NSFont.systemFontOfSize(26), $.NSFontAttributeName);
  a.slice(2).forEach((t, i) => $(t).drawAtPointWithAttributes($.NSMakePoint(40, 450 - 60 * i), font));
  image.unlockFocus;
  var rep = $.NSBitmapImageRep.imageRepWithData(image.TIFFRepresentation);
  rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $()).writeToFileAtomically(a[0], true);
}"""


def picture(path: Path, n, amount, shown=None, company=COMPANY, tax=TAX) -> None:
    """A screenshot of an invoice, QR code and all; `shown` is the total printed when it isn't the one in the code."""
    subprocess.run(["osascript", "-l", "JavaScript", "-e", _DRAW, path, f"01,32,,{number(n)},{amount},20261105,,AB12",
                    f"发票号码：{number(n)}", "开票日期：2026年11月05日", f"名称：{company}", f"纳税人识别号：{tax}",
                    "*餐饮服务*餐费", f"（小写）¥{shown or amount}"], check=True, capture_output=True)


def sheet(path: Path, *rows, total=True) -> Path:
    """Like Ledger X's xlsx: (day, amount, note, voucher[, type]); a negative day marker isn't needed, income is ('+', …)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["序号", "日期", "收入", "支出", "余额", "备注/详见报销清单", "支出类型", "凭证类型", None, "支出类型", "求和项:支出"])
    got = spent = 0
    for i, (day, amount, note, voucher, *rest) in enumerate(rows, 1):
        inc = voucher == "收入"
        got, spent = got + amount * inc, spent + amount * (not inc)
        ws.append([i, day, amount if inc else None, None if inc else amount, None, note, rest[0] if rest else "", "" if inc else voucher])
    if total:
        ws.append(["合计", None, round(got, 2), round(spent, 2)])
    wb.save(path)
    return path


class Box:
    def __init__(self, tmp: Path):
        self.root = tmp
        self.user = tmp / "user"
        self.home = tmp / "user/Library/Mobile Documents/com~apple~CloudDocs/Work/示例/08_报销"
        self.down = self.user / "Downloads"
        self.home.mkdir(parents=True)
        self.down.mkdir()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.user), "XDG_CONFIG_HOME": str(self.user / ".config"),
                    "XDG_STATE_HOME": str(self.user / ".local/state"), "REIMB_TODAY": "2026-12-08", "REIMB_NOTIFY": str(tmp / "told.txt"),
                    "REIMB_LAUNCHCTL": "/usr/bin/true", "LANG": "zh_CN.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        c = self.user / ".config/reimb/config.toml"
        c.parent.mkdir(parents=True)
        c.write_text(f'person = "{PERSON}"\ncompany = "{COMPANY}"\ntax_id = "{TAX}"\namount = "1200"\nhome = "{self.home}"\n', encoding="utf-8")

    def run(self, *args, ok=0, **env) -> str:
        r = subprocess.run([sys.executable, "-m", "reimb.cli", *map(str, args)], env={**self.env, **env}, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           cwd=self.root)
        assert "Traceback" not in r.stderr, r.stderr
        assert ok is None or r.returncode == ok, r.stdout + r.stderr
        return r.stdout + r.stderr

    def talk(self, *args, say=()) -> str:
        """In a terminal, answering each question in turn."""
        pid, fd = pty.fork()
        if not pid:
            os.chdir(self.root)
            os.execve(sys.executable, [sys.executable, "-m", "reimb.cli", *map(str, args)], self.env)
        os.write(fd, "".join(s + "\n" for s in say).encode())
        out = b""
        while True:
            try:
                got = os.read(fd, 65536)
            except OSError:
                break
            if not got:
                break
            out += got
        os.waitpid(pid, 0)
        assert b"Traceback" not in out, out.decode()
        return out.decode().replace("\r\n", "\n")

    @property
    def rec(self) -> dict:
        return json.loads((self.home / ".reimb/records.json").read_text(encoding="utf-8"))

    def use(self, n) -> tuple[str, str]:
        v = self.rec["invoices"][number(n)]
        assert all((self.home / f["path"]).is_file() for f in v["files"]), v
        return v["use"], v["month"]

    def files(self) -> dict[str, bytes]:
        """Everything the user sees, and what the records say."""
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and ".local/state" not in str(p) and "记录备份" not in str(p)}

    def give(self, *invoices) -> None:
        """Collect (n, amount[, day]) as XML invoices."""
        for n, amount, *day in invoices:
            (self.down / f"dzfp_{n}.xml").write_bytes(xml(n, amount, *day))
        self.run("collect", "-y")

    def packs(self) -> list[str]:
        return sorted(p.name for p in (self.home / "打包").glob("*.zip"))


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path.resolve())
    real = Path.home() / "Library/Mobile Documents"
    assert real not in b.home.parents
    return b


@pytest.fixture
def legacy_box(box):
    """Exercise the opt-in legacy automatic matching workflow with its original fixtures."""
    box.env["REIMB_LEGACY"] = "1"
    return box
