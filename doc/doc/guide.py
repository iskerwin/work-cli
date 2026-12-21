"""按任务查本地操作。示例由测试交给正式解析器校验，不运行用户输入。"""
from __future__ import annotations

from . import library

# 关键词、步骤（目的和命令）、结果
FLOWS = {
    "模板": ("空白 套用 复制 手填", [
        ("浏览", "doc list"), ("查看", "doc show 开工报告"),
        ("新建", "doc new 开工报告 -n")],
        "在当前目录得到空白草稿，内容自己填写。用 -o 指定其他目录或文件名。"),
    "样板": ("修改模板 版本 回退", [
        ("复制", "doc template edit 报价单 --open"),
        ("校验", "doc template check 报价单"),
        ("保存", "doc template save 报价单 -n"),
        ("查看", "doc template history 报价单")],
        "在 Office 保存并关闭副本，再校验和保存版本。用 doc template reset 报价单 停用个人版。"),
    "规范": ("统一格式 客户报价单", [
        ("预览", "doc format 报价单 客户清单.xlsx -n"),
        ("另存", "doc format 报价单 客户清单.xlsx -o 报价单.xlsx"),
        ("检查", "doc check 报价单.xlsx --outgoing")],
        "核对含税单价和金额。遇到多张表用 --sheet，列名不同用 --map 单价=原列名。"),
    "填写": ("填表 套打 数据 JSON 会议 会议纪要 纪要", [
        ("字段", "doc fill 会议纪要"),
        ("试填", "doc fill 会议纪要 纪要.docx --set 项目名称=滨江大楼 --set 议题=验收安排 -n"),
        ("检查", "doc check 纪要.docx")],
        "按提供的字段另存 Word，未填项留空。也可用 doc fill 会议纪要 --example 查看 JSON 样例。"),
    "报价": ("客户清单 底价 成本 毛利 议价 改价 折扣", [
        ("导入", "doc quote new 消防报价 --from 客户清单.xlsx --match -n"),
        ("核价", "doc quote show BJ-202612-001"),
        ("改价", "doc quote edit BJ-202612-001 --set 目标总价=980 -n"),
        ("定稿", "doc finalize BJ-202612-001 -n")],
        "底价和对外报价分开。手改 Excel 后先用 doc quote sync 合并，再复核毛利。"),
    "合同": ("起草 签约 已签 质保 付款", [
        ("起草", "doc contract new 设备购销 --quote BJ-202612-001 -n"),
        ("补充", "doc contract edit HT-202612-001 --fill '质保期=24 个月' -n"),
        ("复核", "doc contract review HT-202612-001"),
        ("登记", "doc contract sign HT-202612-001 签署件.pdf -n")],
        "用报价起草合同，实际签署后再登记扫描件。已有两份稿件可查 doc help 对比。"),
    "对比": ("修订 比较 改了什么 合同差异 对比合同", [
        ("对比", "doc contract compare 原稿.docx 修订稿.docx"),
        ("导出", "doc contract compare 原稿.docx 修订稿.docx -o 修订摘要.docx -n")],
        "先在终端看差异，需要留档时另存摘要。"),
    "验收": ("缺件 缺资料 缺什么 验收单 验收资料 移交 竣工 培训", [
        ("提取", "doc extract 验收 合同.docx"),
        ("核量", "doc compare 合同.docx 实收.xlsx"),
        ("合同", "doc format 验收单 合同.docx -n"),
        ("缺件", "doc bundle check 滨江大楼 --stage 验收"),
        ("补稿", "doc bundle make 滨江大楼 --stage 验收 -n"),
        ("清单", "doc form 设备清单.xlsx 验收单.docx --acceptance 设备 -n"),
        ("复查", "doc bundle check 滨江大楼 --stage 验收")],
        "按缺项选补稿或制单。制单输出到指定位置，归入项目后复查。现场记录和签字要另补。"),
    "排版": ("格式 样式 整理Word", [
        ("排版", "doc restyle 方案.docx 新方案.docx -n"),
        ("检查", "doc check 新方案.docx --profile report")],
        "另存一份 Word。核对标题、表格和分页。"),
    "定稿": ("交付 发客户 出PDF 外发", [
        ("检查", "doc check 报价单.xlsx --outgoing"),
        ("定稿", "doc finalize 报价单.xlsx --kind 报价 -n")],
        "严重问题会阻止定稿。只生成文件，不发送。"),
    "合并": ("PDF 合并PDF 拼接", [
        ("合并", "doc convert 甲.pdf 乙.pdf --pdf 合并 -o 合并.pdf -n")],
        "按输入顺序合并。拆分、提取和压缩见 doc convert -h。"),
    "档案": ("找回 查找 查合同 查报价 到期 存档 历史文件", [
        ("检索", "doc list 滨江"), ("详情", "doc show BJ-202612-001"),
        ("到期", "doc list --due"), ("补登", "doc adopt --project 滨江大楼 -n")],
        "list 查已登记的档案。旧项目先预览补登范围。"),
    "撤销": ("退回 恢复 历史 误操作", [
        ("历史", "doc history --steps"), ("预览", "doc undo 20261219-100000 -n")],
        "用历史里的实际编号。fill、form、convert、restyle 另存的文件不记入撤销历史。"),
}


def overview() -> str:
    return "\n".join([
        "本地操作    示例（替换项目名和文件名）",
        "模板  doc list",
        "新建  doc new 报价单",
        "规范  doc format 报价单 客户清单.xlsx -n",
        "提取  doc extract 验收 合同.docx",
        "制单  doc format 验收单 合同.docx -n",
        "填法  doc show 会议纪要",
        "报价  doc help 报价",
        "对比  doc contract compare 原稿.docx 修订稿.docx",
        "缺件  doc bundle check 滨江大楼 --stage 验收",
        "制单  doc form 设备清单.xlsx --acceptance 设备 -n",
        "档案  doc list --archive",
        "",
        "按事查用法  doc help 关键词    全部命令  doc -h",
        "常用流程    " + "  ".join(FLOWS),
        "写入前加 -n 预览。新建空白文档和规范格式都在本机完成。",
    ])


def lookup(query: str) -> dict:
    from .cli import parser
    from .describe import EXAMPLES, TASKS, children

    key = "".join(query.casefold().split())
    if not key:
        return {"概览": overview()}
    for name, (aliases, steps, result) in FLOWS.items():
        if key in [s.casefold() for s in (name, *aliases.split())]:
            return {"任务": name, "步骤": dict(steps), "结果": result}
    for t in library.load():
        if key in (t.name, *t.aliases):
            return {"模板": t.name, "命令": f"doc show {t.name}"}

    found = []

    def walk(p):
        for _, (desc, child) in children(p).items():
            if children(child):
                walk(child)
                continue
            path = child.prog
            if path == "doc help":
                continue
            terms = [path, desc, *EXAMPLES[path]]
            for task, run, keywords, _ in TASKS:
                if run == path or run.startswith(path + " "):
                    terms.extend([task, *keywords])
            if any(key in "".join(s.casefold().split()) for s in terms):
                found.append({"命令": path, "用途": desc, "示例": EXAMPLES[path][0].removesuffix(" -y")})

    walk(parser())
    found.sort(key=lambda r: r["命令"] in ("doc new", "doc ask"))
    return {"匹配": found}
