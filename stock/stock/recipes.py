TOOL = "stock"
OPTIONAL = {"swiftc": "识别单据", "doc": "报价套表"}
FLOWS = {
    "建账": ("设置公司、仓库和物品", [("公司", "config company 示例公司 -n"), ("仓库", "config location 主仓 -n"), ("物品", "item add 网线 --set 单位=米,管理=分段 --pack 箱=305 -n"), ("查看", "show 网线")], "核对物品单位与整箱换算。"),
    "采购": ("下采购单并收货入库", [("供方", "supplier add 示例供应商 -n"), ("下单", "purchase add 网线 5箱 --price 610 --supplier 示例供应商 -n"), ("入库", "inventory receive CG-20261218-A2B3-0001 -n"), ("查看", "show 网线")], "收货时使用实际采购单号。5 箱、每箱 305 米，共 1525 米。"),
    "库存": ("登记期初库存并核对数量", [("录入", "inventory add 网线 700米 --price 2 --location 主仓 -n"), ("详情", "show 网线"), ("查询", "list 库存")], "期初库存只登记一次，采购到货走收货入库。"),
}


def inspect(a):
    from .tui import status
    return status()
