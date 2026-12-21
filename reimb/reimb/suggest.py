"""Rank possible splits for human review. No proposed match here can move an invoice."""
from __future__ import annotations

import http.client
import itertools
import json
from datetime import date


def options(row, invoices):
    """Show exact totals for one, two or three invoices. Bound the search for large pools."""
    def distance(i):
        day = invoices[i]["day"]
        return abs((date.fromisoformat(day) - date.fromisoformat(row["day"])).days) if day else 99999

    ids = sorted((i for i, v in invoices.items() if 0 < v["amount"] <= row["amount"]), key=distance)
    result = [(i,) for i in ids if invoices[i]["amount"] == row["amount"]]
    smaller = [i for i in ids if invoices[i]["amount"] < row["amount"]][:60]
    for size in (2, 3):
        for group in itertools.combinations(smaller, size):
            if len(result) >= 8:
                break
            if sum(invoices[i]["amount"] for i in group) == row["amount"]:
                result.append(group)
    return result[:8]


def rank(model, row, invoices, groups):
    """Optional local Ollama. Send no file, path, invoice number or buyer identity."""
    if not model or len(groups) < 2:
        return None
    choices = [[[invoices[i][k] for k in ("category", "day", "amount")] for i in g] for g in groups]
    prompt = ("按用途和日期挑最可信的发票组合。金额单位分。只返回 JSON 对象，choice 为从 1 开始的序号，不确定填 0。"
              + json.dumps({"账单": [row[k] for k in ("day", "type", "amount")], "组合": choices}, ensure_ascii=False))
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=5)
    try:
        conn.request("POST", "/api/generate", json.dumps(dict(model=model, prompt=prompt, stream=False, format="json")),
                     {"Content-Type": "application/json"})
        reply = conn.getresponse()
        if reply.status != 200:
            return None
        n = json.loads(json.loads(reply.read(65536))["response"])["choice"]
        return n - 1 if type(n) is int and 1 <= n <= len(groups) else None
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return None
    finally:
        conn.close()
