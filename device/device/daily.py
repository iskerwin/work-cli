"""检查新安装照片，每批提醒一次，不运行识别。"""
import os
import subprocess
from pathlib import Path

from . import DeviceError, paths, photos, records, rules


def new_photos(project: Path) -> list[Path]:
    forms = [p for p in project.glob('*_验收单_设备安装*.xlsx') if not p.name.startswith(('~$', '.'))]
    since = max((p.stat().st_mtime for p in forms), default=0)
    result = []
    for p in photos.photos(project / photos.PHOTO_DIR):
        st = p.stat()
        if getattr(st, 'st_birthtime', st.st_mtime) > since:
            result.append(p)
    return result


def fresh(root: Path) -> list[tuple[Path, list[Path]]]:
    """New photos relative to each installation record, or the legacy acceptance workbook."""

    result = []
    folders = {p.parent for p in root.glob(f'*/01_客户项目/*/**/{records.NAME}') if not paths.skipped(p) and not p.is_symlink()}
    for folder in sorted(folders):
        try:
            _, state, _ = records.load(folder)
            _, changed, _ = records.changes(folder, state)
        except (DeviceError, OSError, KeyError, ValueError):
            continue
        if changed:
            result.append((folder, [folder / name for name in changed]))
    for folder in sorted(root.glob(f'*/01_客户项目/*/{photos.PHOTO_DIR}')):
        if not folder.is_dir() or folder.is_symlink() or paths.skipped(folder):
            continue
        project = folder.parent
        if project / photos.PHOTO_DIR not in folders and (new := new_photos(project)):
            result.append((project, new))
    return result


def notify(message: str) -> None:
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "设备台账"\nend run'
    subprocess.run(['osascript', '-e', script, message], check=True)


def run() -> int:
    root = rules.root() or Path(os.environ.get('TIDY_WORK') or Path.home() / 'Library/Mobile Documents/com~apple~CloudDocs/Work')
    if not root.is_dir():
        return 0
    state = paths.state_dir() / 'photos-notified'
    before = state if state.exists() else Path.home() / '.local/state/tidy/photos-notified'
    seen = set(before.read_text().splitlines()) if before.is_file() else set()
    for project, new in fresh(root):
        key = str(project) + "\t" + ",".join(f"{p.name}:{photos.digest(p)}" for p in new)
        if key not in seen:
            notify(f"{project.name}：{len(new)} 张新安装照片")
            seen.add(key)
            state.parent.mkdir(parents=True, exist_ok=True)
            tmp = state.with_suffix('.tmp')
            tmp.write_text("\n".join(sorted(seen)) + "\n")
            tmp.replace(state)
    return 0
