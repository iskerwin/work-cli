TOOL = "device"
OPTIONAL = {"swiftc": "本机识别", "project": "项目联动"}
FLOWS = {
    "登记": ("添加设备并核对清单", [("清单", "list 滨江大楼"), ("登记", "add 滨江大楼 --set 设备类型=烟感 --set 设备序列号=SN001 -n"), ("核查", "check 滨江大楼")], "核对永久编号和序列号，冲突时先检查原表。"),
    "入库": ("从安装照片生成平台入库表", [("扫描", "scan 安装照片 -n"), ("导出", "platform export 安装照片 -n"), ("核查", "check 滨江大楼")], "平台实际处理后用 device platform import -h 查看如何回填结果。"),
    "验收": ("准备设备验收单", [("核查", "check 滨江大楼"), ("制单", "accept 滨江大楼 --style 安装 --pending -n"), ("清单", "list 滨江大楼")], "核对数量和现场记录。实际签收后才用 --confirm-date 登记日期。"),
}


def inspect(a):
    from . import rules
    root = rules.root(a.root)
    return {"目录": "可用" if root and root.is_dir() else "未配置或不可用，运行 device config"}
