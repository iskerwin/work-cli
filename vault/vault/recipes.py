TOOL = "vault"
OPTIONAL = {"hdiutil": "实际创建及挂载映像时需要"}
FLOWS = {
    "保存": ("加密保存恢复码", [("状态", "status"), ("新建", "create -n"), ("保存", "add ./恢复码.txt -n")], "已有映像跳过新建。保存后默认保留明文原件。口令仅在系统提示时输入。"),
    "取回": ("取回文件并关闭映像", [("查看", "list"), ("取回", "get vault:甲公司/恢复码.txt ./取回 -n"), ("状态", "status")], "取回副本是明文。映像仍打开时运行 vault close。"),
    "备份": ("备份加密映像", [("状态", "status"), ("备份", "backup /Volumes/备份盘 -n")], "先确认映像已推出，保留原映像，并核对备份位置。"),
}


def inspect(a):
    from . import config
    path = config.image(getattr(a, "image", None))
    return {"映像": "文件存在，打开状态请用 vault status 查看" if path.is_file() else "文件不存在，运行 vault status"}
