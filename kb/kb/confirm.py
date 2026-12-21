"""所有工具共用的确认和退出码。修改后从仓库根目录用 uv run --no-project tools/sync_usage.py 同步到各工具。

退出码：0 完成或仅预览；1 有待处理事项（加 -n 时也一样）；2 出错；3 没有执行（回答了不执行，或不在终端又没加 -y）；130 取消（^C）。"""
# @internal
import sys

DONE, PENDING, FAILED, NOT_RUN, CANCELLED = 0, 1, 2, 3, 130
EXITS = "退出码：0 完成或仅预览，1 有待处理事项（-n 时也一样），2 出错，3 没有执行（没有确认，或不在终端又没加 -y），130 取消。"
YES = ("y", "yes", "是")
PREVIEW = "（仅预览，没有执行）"
NO_TERMINAL = "没有执行：不在终端里，确认无误后加 -y"
DECLINED = "已取消，没有执行"


def agree(a, question: str, terminal: bool) -> bool:
    """写入前唯一的确认：-n 不执行；-y 直接执行；--json 或不在终端时不问、不执行；其余在终端里问一次。

    terminal 由各工具自己的 tty() 给出，测试可以替换。不执行时在标准错误说明原因（--json 时不说），预览由 stopped 说明。"""
    if getattr(a, "dry_run", False):
        return False
    if getattr(a, "yes", False):
        return True
    quiet = getattr(a, "json", False)
    if quiet or not terminal:
        if not quiet:
            print(NO_TERMINAL, file=sys.stderr, flush=True)
        return False
    try:
        answer = input(f"{question.rstrip('？?')}？[y/N]：").strip().lower()
    except EOFError:
        answer = ""
    if answer in YES:
        return True
    print(DECLINED, file=sys.stderr, flush=True)
    return False


def stopped(a, pending: bool = False) -> int:
    """没有执行时的退出码：-n 为 0，有待处理事项为 1；没有确认为 3。"""
    if getattr(a, "dry_run", False):
        if not getattr(a, "json", False):
            print(PREVIEW, flush=True)
        return PENDING if pending else DONE
    return NOT_RUN
