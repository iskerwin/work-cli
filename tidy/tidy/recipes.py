TOOL = "tidy"
OPTIONAL = {"kb": "索引刷新", "vault": "敏感文件另存"}
FLOWS = {
    "归档": ("把文件归入指定目录", [("归档", "archive ./合同.pdf --to ./资料 -n"), ("历史", "history"), ("撤销", "undo -n")], "核对原路径和目标位置。撤销前确认对应的操作编号。"),
    "整理": ("整理下载目录并查找文件", [("检查", "check"), ("预览", "sort -n"), ("查找", "find 验收")], "只确认需要的移动，留意保护和跳过原因。"),
    "查重": ("查找重复文件", [("查重", "dupes ./资料"), ("记录", "history")], "先查重复组，核对路径和保留版本。"),
}


def inspect(a):
    from . import config
    cfg = config.load()
    return {"范围": f"{len(cfg.scopes)} 个目录", "缺失": f"{len(cfg.missing)} 个目录"}
