TOOL = "project"
OPTIONAL = {"doc": "文档", "device": "设备", "stock": "库存"}
FLOWS = {
    "立项": ("新建客户项目", [("查看", "config"), ("新建", "new 广州_滨江大楼 --company 甲公司 --mode 标准 --category 智慧消防 -n"), ("详情", "show 滨江大楼")], "检查公司、项目目录和阶段。已有目录用 project adopt -n。"),
    "资料": ("归档合同并检查缺件", [("查找", "list 滨江"), ("归档", "add 滨江大楼 合同.pdf --as 合同 -n"), ("检查", "check 滨江大楼")], "核对归档位置和仍缺的必备资料。"),
    "进度": ("跟进项目状态和验收", [("详情", "show 滨江大楼"), ("更新", "edit 滨江大楼 --status 待验收 -n"), ("核查", "check 滨江大楼")], "核对实际进度后再更新，状态变化会影响待补资料。"),
}


def inspect(a):
    from . import config
    root = config.load(a.root).root
    return {"目录": "可用" if root and root.is_dir() else "未配置或不可用，运行 project config"}
