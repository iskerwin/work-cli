import json
import sys
from . import confirm
from .core import completion, hint

def parser():
    from . import cli
    p = hint.Parser(prog="deck")
    p.summary = cli.SUMMARY
    cli.build(p)
    return p

def trees():
    return list(hint.command_tree(parser()))

def main():
    from . import cli
    args = sys.argv[1:]
    if args == ["--describe"]:
        from .core import describe
        return describe.emit()
    if args == ["--describe-commands"]:
        print(json.dumps({"version": 1, "commands": trees()}, ensure_ascii=False))
    elif args[:1] == ["--print-completion"]:
        print(completion.zsh(parser()))
    elif args and args[0].split("=")[0] == "--pick":
        parser()
        print("\n".join(completion.pick(args[0].partition("=")[2] or "".join(args[1:2]))))
    else:
        try:
            return cli.main(args)
        except (KeyboardInterrupt, EOFError):
            print("\n已取消", file=sys.stderr)
            return confirm.CANCELLED
