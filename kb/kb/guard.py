"""敏感内容：凭据（发现就不收录、不保存）、需要限制范围的内容（自动提高级别）、脱敏。

判断靠写法，不能保证找全；README 写明了局限。凭据的值不会出现在任何返回文字或报错里。"""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field

from . import KbError
from .config import stricter

_WORD = r"(?:密\s?码|口\s?令|密\s?钥|私\s?钥|助记词|恢复码|授权码|激活码|访问令牌|令牌|pass\s?word|passwd|passphrase|pwd|secret(?:[ _-]?key)?|api[ _-]?key|access[ _-]?key(?:[ _-]?(?:id|secret))?|private[ _-]?key|(?:access|auth|refresh|bearer)?[ _-]?token|psk|pre-shared-key|credentials?)"
_CN = r"(?:密\s?码|口\s?令|私\s?钥|密\s?钥|助记词|恢复码|授权码|激活码|令牌)"
SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY[A-Z ]*-----|PuTTY-User-Key-File"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_[0-9A-Za-z]{20,}|\bgithub_pat_\w{20,}|\bsk-[0-9A-Za-z_-]{16,}|\bxox[abprs]-[0-9A-Za-z-]{10,}|\bAIza[0-9A-Za-z_-]{30,}|\bLTAI[0-9A-Za-z]{12,}"),
    re.compile(r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}"),
]
# 后面跟着值的写法；值是不是占位由 _real 判断
_KEYED = [
    re.compile(rf"{_WORD}[\w（(）)\[\]\"'` *]{{0,12}}?\s*(?:[:：=＝]|=>|->)", re.I),  # 密码：、password =
    re.compile(rf"{_WORD}\s*(?:是|为|改为|改成|设为|默认)\s*(?=[:：]?\s*[`\"'「“]?[!-~]{{3,}})", re.I),
    re.compile(r"\b(?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?(?:(?:bearer|basic|digest|token|apikey)\b)?|\bbearer\s+(?=[\w.~+/=-]{8,})|\b(?:set-)?cookie\s*:|\bx-[\w-]*(?:key|token|secret)\s*:", re.I),
    re.compile(r"(?:账号|帐号|用户名|user(?:name)?)\s*[/／]\s*(?:密码|口令|pass\w*)\s*[:：=]?", re.I),
    re.compile(r"\b[a-z][a-z0-9+.-]{1,15}://[^\s/:@<>]{1,64}:(?=[^\s/@<>]{1,128}@)", re.I),
    re.compile(r"^\s*(?:enable\s+(?:secret|password)|(?:username|local-user)\s+\S+.*\b(?:password|secret)|(?:password|secret|key-string|wpa-passphrase)|snmp-(?:server|agent)\s+community(?:\s+(?:read|write))?|(?:radius|tacacs)\S*.*\bkey|(?:isakmp|ike).*\bkey|pre-shared-key(?:\s+(?:local|remote|address))*)(?:\s+(?:\d|cipher|simple|irreversible-cipher))?[ \t]+(?=\S)", re.I | re.M),
]
# 没有分隔符直接连着的，路径和文件名里常见：密码_abc123、密码 换行 abc123
_NEAR = re.compile(rf"(?:{_CN}|pass\s?word|passwd|pwd)[\s_\-/\\.·]*(?![:=])(?=([!-~]{{4,}}))", re.I)
_HOLD = re.compile(r"""(?:vault:[^\s，。；,;|]+|见\s*vault[^\s，。；,;|]*|(?:[*＊●•]+|[xX]{3,})|<[^>\n]{0,20}>|\[[^\]\n]{0,12}\]|【[^】\n]{0,12}】|[（(]?已?脱敏[）)]?|无|空|-+|_+|/|\.{3,}|…+)(?=$|[\s，。；,;|）)、"'`*])""")
_VERSIONISH = re.compile(r"(?:v?\d{1,3}(?:\.\d+)*|(?:19|20)\d{4}(?:\d{2})?|(?:19|20)\d\d-\d\d(?:-\d\d)?)(?:[._-](?:docx?|xlsx?|pdf|md|txt|pptx?))?$", re.I)


def _real(text: str, at: int) -> bool:
    """at 之后是不是真的有值。占位符要占满整个值才放过：占位后面还跟着内容的照样算。"""
    lines = text[at:at + 600].split("\n")
    for n, line in enumerate(lines[:4]):
        rest = re.sub(r"^[ \t\u3000|*`\"'“「>]+|^\s*[-+]\s+|^\s*\d+[.、)]\s+", "", line) if n else re.sub(r"^[ \t\u3000`\"'“「]+", "", line)
        if n == 0:
            rest = re.sub(r"^\*{1,2}[ \t]*(?=[^*\s])", "", rest)  # **密码：** 值
        if not rest.strip():
            continue
        if m := _HOLD.match(rest):
            # 占位之后同一行还有像凭据的词（vault 引用本身不算）
            tail = re.sub(r"vault:\S+", " ", rest[m.end():])
            return any(_tokenish(w) for w in re.findall(r"[!-~]{4,}", tail))
        if rest[0] in "，。；|":
            return False
        if n == 0:
            return True
        word = re.split(r"[\s，。；|]", rest, maxsplit=1)[0].strip("`*\"'”」")
        return len(word) >= 3 and (word.isascii() and not word.startswith("#") or (any(c.isdigit() for c in word) and len(word) <= 40 and len(word) == len(rest.strip())))
    return False


def _tokenish(word: str) -> bool:
    word = word.strip(".,;:()[]\"'`")
    return len(word) >= 4 and bool(re.search(r"\d|[!@#$%^&*]", word)) and not _VERSIONISH.match(word)


_HEAD = re.compile(rf"^\W*(?:[\w/ （(]{{0,10}})?{_WORD}[\w）) *]{{0,6}}\W*$", re.I)
_PLACE = re.compile(r"^(?:vault:.*|见\s*vault.*|[*＊●•xX-]{1,}|无|空|/|已?脱敏|<.*>|\[.*\]|【.*】)$", re.I)
NAMES = re.compile(r"密码|账号|帐号|授权码|口令|私钥|密钥|助记词|恢复码|\bid_(?:rsa|ed25519|ecdsa)\b|\.(?:pem|key|p12|pfx|ppk|kdbx|keystore|jks|env)$|^\.env", re.I)

IP = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\d.])")
IP6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{1,4}:){2,7}(?::?[0-9a-f]{1,4}){1,6}(?![\w:])|(?<![\w:])(?:[0-9a-f]{1,4}:){1,6}:(?:[0-9a-f]{1,4})?(?![\w:])", re.I)
MAC = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])|(?<![0-9A-Fa-f])[0-9A-Fa-f]{4}[.-][0-9A-Fa-f]{4}[.-][0-9A-Fa-f]{4}(?![0-9A-Fa-f])")
PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}(?!\d)|(?<!\d)0\d{2,3}[- ]\d{7,8}(?!\d)")
IDCARD = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:[0-2]\d|3[01])\d{3}[\dXx](?!\d)")
MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
BANK = re.compile(r"(?:账\s*号|帐\s*号|卡号|开户行账号)\s*[:：|]?\s*(?:\d[ ]?){12,24}")
LIMITED = re.compile(r"底价|进价|成本价|采购价|采购单价|采购成本|成本合计|毛利|供应商报价|报价系数|加价率")
PRICE = re.compile(r"((?:底价|进价|成本价|采购价|采购单价|采购成本|成本合计|成本|毛利率?|单价|合价|总价|金额|报价|合计)[^\d\n]{0,8})(?:[¥￥]\s*)?(\d[\d,]*(?:\.\d+)?)(\s*(?:万元|万|元|%))?")
MONEY = re.compile(r"[¥￥]\s*\d[\d,]*(?:\.\d+)?\s*(?:万元|万|元)?|(?<![\w.])\d[\d,]*(?:\.\d+)?\s*(?:万元|元)(?!件)")
PERSON = re.compile(r"((?:客户(?:名称|单位)?|甲方|建设单位|业主(?:单位)?|联系人|收件人|项目经理|负责人|(?:项目|安装|通讯|联系)?地址)(?:（[^）\n]{0,8}）)?\s*[:：|]\s*)([^\n|，。；]{2,40})")
TOPOLOGY = re.compile(r"网络拓扑|IP\s*(?:地址)?\s*规划|IP\s*地址表|VLAN\s*规划", re.I)


def has_secret(text: str) -> bool:
    """像不像含有密码、密钥或令牌。宁可多报。"""
    text = unicodedata.normalize("NFKC", text)
    if any(p.search(text) for p in SECRETS) or any(_real(text, m.end()) for p in _KEYED for m in p.finditer(text)):
        return True
    for m in _NEAR.finditer(text):
        if not _HOLD.match(text, m.end()) and _tokenish(m[1]):
            return True
    return any(_row_secret(rows) for rows in _tables(text))


def path_secret(path) -> bool:
    """整条路径里有没有凭据，上级目录也算。有的话路径不能进索引、历史、提示和日志。"""
    parts = [p for p in str(path).split("/") if p]
    return has_secret("\n".join(parts)) or any(has_secret(p) for p in parts)


def shown(path) -> str:
    """提示里用的路径。"""
    return "（路径疑似含凭据，不显示）" if path_secret(path) else str(path)


def _tables(text: str) -> list[list[list[str]]]:
    out, now = [], []
    for line in text.splitlines():
        if line.count("|") >= 1:
            now.append([c.strip() for c in line.strip().strip("|").split("|")])
        elif now:
            out.append(now)
            now = []
    return [*out, now] if now else out


def _row_secret(rows: list[list[str]]) -> bool:
    """表头是「密码」：下面的格子有内容；或同一行右边就是值。"""
    for n, row in enumerate(rows):
        for c, cell in enumerate(row):
            if len(cell) > 24 or not _HEAD.match(cell):
                continue
            below = [r[c] for r in rows[n + 1:] if len(r) > c]
            right = row[c + 1:c + 2]
            if any(v and not _PLACE.match(v) and not re.fullmatch(r":?-+:?", v) for v in below):
                return True
            if any(re.fullmatch(r"[!-~]{3,}", v) and not _PLACE.match(v) and not _HEAD.match(v) for v in right):
                return True
    return False


def refuse_secret(text: str, what: str) -> None:
    if has_secret(text):
        raise KbError(f"{what} 里疑似有密码、密钥或令牌，没有处理。请自己用 vault 加密存放，这里只写引用，如 凭据: vault:位置/名称")


def vault_ref(text: str) -> str:
    """凭据只接受 vault 里的位置。kb 不读取、不写入 vault。"""
    if not re.fullmatch(r"vault:[^\s:=：＝][^\n:=：＝]{0,200}", text) or has_secret(text[6:]):
        raise KbError("凭据只能写成 vault:位置/名称，不能写密码本身")
    return text


def is_ip(text: str) -> bool:
    try:
        ipaddress.ip_network(text, strict=False)
    except ValueError:
        return False
    return True


def has_ip(text: str) -> bool:
    return any(is_ip(m[0]) for m in IP.finditer(text)) or any(is_ip(m[0]) for m in IP6.finditer(text))


def floor(text: str) -> tuple[str, list[str]]:
    """内容至少该是什么级别，和原因。"""
    why = []
    if m := LIMITED.search(text):
        why.append(("机密", f"含「{m[0]}」"))
    if IDCARD.search(text) or BANK.search(text):
        why.append(("机密", "含证件或银行账号"))
    if has_ip(text) or MAC.search(text):
        why.append(("内部", "含 IP 或 MAC 地址"))
    if TOPOLOGY.search(text):
        why.append(("内部", "含网络拓扑或地址规划"))
    if PHONE.search(text) or PERSON.search(text):
        why.append(("内部", "含客户或联系人资料"))
    return (stricter(*(x for x, _ in why)) if why else "公开"), [y for _, y in why]


def company_only(text: str) -> str:
    """不能放在共享库里的内容；返回原因，没有则为空。"""
    if m := LIMITED.search(text):
        return f"含「{m[0]}」，限公司内部"
    if IDCARD.search(text) or BANK.search(text):
        return "含证件或银行账号，限公司内部"
    if re.search(r"(?:客户(?:名称|单位)?|甲方|建设单位|业主单位)\s*[:：|]\s*[^\s|，。；]{2,}", text):
        return "含客户资料，限公司内部"
    return ""


@dataclass
class Redacted:
    text: str
    found: list[tuple[str, str, str]] = field(default_factory=list)  # (种类, 原文, 代号)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for kind, _, _ in self.found:
            out[kind] = out.get(kind, 0) + 1
        return out

    def restore(self, text: str) -> str:
        for _, old, new in sorted(self.found, key=lambda x: -len(x[2])):
            text = text.replace(new, old)
        return text


def redact(text: str, names: dict[str, str] | None = None) -> Redacted:
    """换成代号：同一个内容始终是同一个代号。names：{要隐去的词: 种类}。有凭据时拒绝，不尝试隐去。"""
    refuse_secret(text, "内容")
    out, seen = Redacted(text), {}

    def code(kind: str, value: str) -> str:
        if (kind, value) not in seen:
            seen[kind, value] = f"[{kind}{sum(k == kind for k, _ in seen) + 1}]"
            out.found.append((kind, value, seen[kind, value]))
        return seen[kind, value]

    def sub(pattern: re.Pattern, kind: str, ok=lambda s: True) -> None:
        out.text = pattern.sub(lambda m: code(kind, m[0]) if ok(m[0]) else m[0], out.text)

    for word in sorted((w for w in names or {} if len(w) > 1), key=len, reverse=True):
        out.text = re.sub(re.escape(word), lambda m, w=word: code(names[w], m[0]), out.text, flags=re.I)
    out.text = PERSON.sub(lambda m: m[1] + (m[2] if re.fullmatch(r"\s*(?:\[[^\]]+\]\s*)+", m[2]) else code("客户资料", m[2].strip())), out.text)
    sub(re.compile(r"(?:file|obsidian)://\S+|(?<![\w/.])(?:~|/(?:Users|home|Volumes|private|tmp|var))/[^\s)>\]|]+"), "路径")
    sub(IDCARD, "证件")
    sub(BANK, "银行账号")
    sub(MAC, "MAC")
    sub(IP, "IP", is_ip)
    sub(IP6, "IP", is_ip)
    sub(MAIL, "邮箱")
    sub(PHONE, "电话")
    out.text = PRICE.sub(lambda m: m[1] + code("金额", m[2] + (m[3] or "")), out.text)
    sub(MONEY, "金额")
    return out
