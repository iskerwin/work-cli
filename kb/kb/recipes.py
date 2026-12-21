TOOL = "kb"
OPTIONAL = {"swiftc": "本机识别", "doc": "文档处理"}
FLOWS = {
    "建库": ("建立知识库并收录笔记", [("建库", "config library 技术共享 --dir ~/笔记 -n"), ("记录", "add 网关已更换电源模块 --library 技术共享 -n"), ("搜索", "find 网关")], "找到刚才的笔记，核对归属和可见范围。"),
    "检索": ("查找资料和核对来源", [("搜索", "find 烟感"), ("查看", "show JTY-2"), ("核查", "check")], "按搜索结果中的标识查看详情，确认来源和版本。"),
    "产品": ("建立产品档案并预览导出", [("新建", "new 产品 烟感 --set 型号=JTY-2 -n"), ("检索", "find JTY-2"), ("导出", "export JTY-2 -n")], "外发前复核脱敏范围和版本。"),
}


def inspect(a):
    from . import config
    scope = config.load().scope(a.company, a.level)
    return {"可见": f"{len(scope.libraries)} 个库", "缺失": f"{sum(not lib.path.is_dir() for lib in scope.libraries)} 个库目录"}
