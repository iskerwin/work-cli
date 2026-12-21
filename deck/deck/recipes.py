TOOL = "deck"
OPTIONAL = {"uv": "构建课件", "codex": "辅助起草", "claude": "辅助起草"}
FLOWS = {
    "新建": ("复制可编辑 PPT 样板", [("复制", "new --from 模板.pptx -o 汇报.pptx -n")], "副本保留全部页面和备注，外发前核对。"),
    "归档": ("收集演示文稿和素材", [("预览", "harvest ./任务 --to ./示例｜DEMO/05_宣传推广/安防 -n"), ("历史", "history")], "核对保留的原件、成品位置和待确认素材。默认不调用模型。"),
    "课件": ("构建培训课件", [("构建", "build 消防培训 --out ./课件 -n")], "按 Tab 选择已安装的课程，核对网页、阅读版和学习手册。"),
    "撤销": ("撤销一次归档", [("历史", "history"), ("撤销", "undo 20261221-100000 -n")], "按记录选择编号，核对后续被修改的文件。"),
}


def inspect(a):
    from pathlib import Path
    from .cli import courses
    return {"课程": f"{len(courses())} 门", "模型": "已配置启动脚本" if (Path.home() / ".config/shell/functions.zsh").is_file() else "未发现启动脚本，本地复制与归档可用"}
